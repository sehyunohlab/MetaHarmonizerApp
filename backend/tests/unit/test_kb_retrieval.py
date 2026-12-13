"""App-side KB retrieval tests.

The FAISS vector retrieval lives inside the upstream engine (needs the full KB
bundle — covered by the gated real-engine ontology job). What the *app* owns and
must keep working is:

  1. the ``/ontology/search`` index, built from the real curated NCIT/UBERON KB
     data, and its fuzzy retrieval, and
  2. ``_corpus_label_to_id`` — recovering an ontology code from the KB corpus by
     label (the engine returns only the label).

These run without torch/FAISS/models, so they belong in the fast suite. So does
``/ontology/suggest``, which matches a study's unmatched values against the same
index.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from app.routers.ontology import _SEARCH_INDEX, search_ontology


def test_search_index_built_from_real_kb() -> None:
    # Built at import from ONTOLOGY_MAP + field_value_dict.json (real KB data).
    assert len(_SEARCH_INDEX) > 50
    for entry in _SEARCH_INDEX[:25]:
        assert entry["term"]
        assert entry["ontology"]
        assert entry["ontology_id"]
        assert entry["search_key"]


@pytest.mark.asyncio
async def test_ontology_search_retrieves_an_indexed_term() -> None:
    sample = _SEARCH_INDEX[0]
    term = sample["term"]

    results = await search_ontology(query=term, ontology="", limit=25)

    assert results, f"no results for indexed term {term!r}"
    matched = [r for r in results if r.term.lower() == term.lower()]
    assert matched, f"search for {term!r} did not return itself"
    top = matched[0]
    assert 0.0 <= top.score <= 1.0
    assert ":" in top.ontology_id  # e.g. NCIT:C2955 / UBERON:0001988


@pytest.mark.asyncio
async def test_ontology_search_filter_by_prefix() -> None:
    prefixes = {e["ontology"] for e in _SEARCH_INDEX}
    assert prefixes
    prefix = "NCIT" if "NCIT" in prefixes else next(iter(prefixes))

    results = await search_ontology(query="a", ontology=prefix, limit=15)

    assert all(r.ontology == prefix for r in results)


def test_search_index_has_no_placeholder_unknown_ids() -> None:
    assert len(_SEARCH_INDEX) > 50
    for entry in _SEARCH_INDEX:
        assert entry["term"]
        assert entry["ontology"]
        assert entry["ontology_id"]
        assert entry["ontology_id"].lower() != "ncit:unknown"
        assert not entry["ontology_id"].lower().endswith(":unknown")
        assert ":" in entry["ontology_id"]


@pytest.mark.asyncio
async def test_ontology_search_indexes_real_on_disk_corpora(tmp_path, monkeypatch) -> None:
    from app.routers import ontology as onto_router
    from app.services import harmonizer

    corpus_dir = tmp_path / "corpus" / "retrieved_ontologies"
    corpus_dir.mkdir(parents=True)
    (corpus_dir / "ncit_disease_corpus.csv").write_text(
        "label,obo_id\nPancreatic Ductal Adenocarcinoma,NCIT:C9120\nObsolete Fake Term,NCIT:C999999\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("METAHARMONIZER_DATA_DIR", str(tmp_path))
    harmonizer._load_corpus_terms_cached.cache_clear()
    onto_router._cached_search_index.cache_clear()
    try:
        results = await search_ontology(query="Pancreatic Ductal Adenocarcinoma", ontology="NCIT", limit=10)
        assert any(
            r.term == "Pancreatic Ductal Adenocarcinoma" and r.ontology_id == "NCIT:C9120"
            for r in results
        )
        # Obsolete labels must be filtered out; CURIE auto-resolution works too.
        assert harmonizer.resolve_term_curie("Pancreatic Ductal Adenocarcinoma") == "NCIT:C9120"
        assert harmonizer.resolve_term_curie("Obsolete Fake Term") is None
        assert not harmonizer.is_valid_ontology_curie("NCIT:unknown")
    finally:
        harmonizer._load_corpus_terms_cached.cache_clear()
        onto_router._cached_search_index.cache_clear()


@pytest.mark.asyncio
async def test_suggest_matches_the_most_frequent_values_in_a_worker_thread(monkeypatch) -> None:
    from app.routers import ontology as onto_router

    def row(mapping_id: int, raw: str, term: str | None = None) -> dict:
        return {"id": mapping_id, "raw_value": raw, "ontology_term": term, "curator_term": None}

    rows = [
        row(1, "lung"),
        row(2, "Lung"),
        row(3, "liver"),
        row(4, "kidney"),
        row(5, "kidney"),
        row(6, "brain", term="Brain"),
    ]

    class FakeSession:
        closed = False

        async def close(self) -> None:
            self.closed = True

    db = FakeSession()
    matched: list[tuple[str, bool, bool]] = []

    def fake_match(value: str):
        on_loop = threading.current_thread() is threading.main_thread()
        matched.append((value, on_loop, db.closed))
        return {"term": value.title(), "ontology_id": "UBERON:0000001"}, 0.9

    async def get_study(_db, _study_id):
        return {"owner_id": 7}

    async def get_rows(_db, _study_id):
        return rows

    monkeypatch.setattr(onto_router.studies_repo, "get_study", get_study)
    monkeypatch.setattr(onto_router.ontology_repo, "get_ontology_mappings", get_rows)
    monkeypatch.setattr(onto_router, "_best_index_match", fake_match)
    monkeypatch.setattr(onto_router, "SUGGEST_MAX_VALUES", 2)

    result = await onto_router.suggest_ontology_terms(
        "study1",
        threshold=0.85,
        user=SimpleNamespace(id=7, role="curator", is_anonymous=False),
        db=db,
    )

    # Only the two values on the most rows are checked; "liver" is reported as unchecked.
    assert sorted(value for value, _, _ in matched) == ["kidney", "lung"]
    assert sorted(result["suggestions"]) == ["1", "2", "4", "5"]
    assert result["unchecked"] == 1
    # Matched off the event loop, after the DB connection went back to the pool.
    assert not any(on_loop for _, on_loop, _ in matched)
    assert all(closed for _, _, closed in matched)


@pytest.mark.asyncio
async def test_suggest_allows_one_call_per_user_at_a_time(monkeypatch) -> None:
    from fastapi import HTTPException

    from app.routers import ontology as onto_router

    started, release = threading.Event(), threading.Event()

    def fake_match(value: str):
        if value == "slow":
            started.set()
            release.wait(10)
        return {"term": value.title(), "ontology_id": "UBERON:0000001"}, 0.9

    async def get_study(_db, study_id):
        return {"owner_id": int(study_id)}

    async def get_rows(_db, study_id):
        raw = "slow" if study_id == "7" else "fast"
        return [{"id": 1, "raw_value": raw, "ontology_term": None, "curator_term": None}]

    class FakeSession:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(onto_router.studies_repo, "get_study", get_study)
    monkeypatch.setattr(onto_router.ontology_repo, "get_ontology_mappings", get_rows)
    monkeypatch.setattr(onto_router, "_best_index_match", fake_match)

    def suggest(user_id: int):
        user = SimpleNamespace(id=user_id, role="curator", is_anonymous=False)
        return onto_router.suggest_ontology_terms(
            str(user_id), threshold=0.85, user=user, db=FakeSession()
        )

    first = asyncio.create_task(suggest(7))
    try:
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()

        # The same user can't queue a second call while the first one runs...
        with pytest.raises(HTTPException) as exc:
            await suggest(7)
        assert exc.value.status_code == 429
        # ...while another user's call goes ahead.
        other = await asyncio.wait_for(suggest(8), timeout=5)
        assert other["count"] == 1
        assert not first.done()
    finally:
        release.set()
        result = await first

    assert result["count"] == 1
    assert (await suggest(7))["count"] == 1  # the slot is free once the call ends


def test_corpus_label_to_id_recovers_codes(tmp_path, monkeypatch) -> None:
    from app.engine_adapter import _ontology

    corpus_dir = tmp_path / "corpus" / "retrieved_ontologies"
    corpus_dir.mkdir(parents=True)
    (corpus_dir / "ncit_disease_corpus.csv").write_text(
        "label,obo_id\ncolorectal carcinoma,NCIT:C2955\nadenoma,NCIT:C2855\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("METAHARMONIZER_DATA_DIR", str(tmp_path))
    _ontology._corpus_label_to_id.cache_clear()
    try:
        mapping = _ontology._corpus_label_to_id("disease", "ncit")
        assert mapping["colorectal carcinoma"] == "NCIT:C2955"
        assert mapping["adenoma"] == "NCIT:C2855"
    finally:
        _ontology._corpus_label_to_id.cache_clear()
