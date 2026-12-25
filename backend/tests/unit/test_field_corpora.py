"""Per-field ontology corpora from a target schema's data dictionary (the lab's
design: shbrief/MetaHarmonizerSchemaRegistry scripts/README.md and the engine's
``knowledge_db/combined_corpus_builder``).

Covers the units derived from dictionary entries, the installed check, and the
per-unit engine runs merged by score, with a fake engine. Needs the engine
package for its corpus helpers.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pandas")
pytest.importorskip("metaharmonizer")
import pandas as pd  # noqa: E402

from app.engine_adapter import _field_corpora as fc  # noqa: E402
from app.engine_adapter import _ontology  # noqa: E402


def _row(**cells):
    row = {
        "col.name": "field",
        "col.class": "character",
        "corpus.type": "NA",
        "allowedvalues": "NA",
        "static.enum": "NA",
        "dynamic.enum": "NA",
        "dynamic.enum.property": "NA",
    }
    row.update({key.replace("_", "."): value for key, value in cells.items()})
    return row


def test_each_dynamic_root_is_a_unit_and_unfetchable_ontologies_are_left_out():
    corpus = fc.field_corpus(_row(dynamic_enum="NCIT:C7057|HANCESTRO:0004|NCBITaxon:1"))

    assert [unit.key for unit in corpus.units] == ["ncit_c7057_descendant"]
    assert corpus.units[0].root == "NCIT:C7057"
    assert [reason.split(":")[0] for reason in corpus.left_out] == ["HANCESTRO", "NCBITaxon"]


def test_a_root_the_engine_ships_uses_its_corpus_unless_only_children():
    (unit,) = fc.field_corpus(_row(dynamic_enum="UBERON_0001062")).units
    assert unit.root == "UBERON:0001062"
    assert unit.official == ("bodysite", "uberon")

    (unit,) = fc.field_corpus(
        _row(dynamic_enum="UBERON:0001062", dynamic_enum_property="children")
    ).units
    assert (unit.prop, unit.official) == ("children", None)


def test_allowed_values_bind_to_static_ids_by_position_one_unit_per_ontology():
    corpus = fc.field_corpus(
        _row(allowedvalues="Healthy|feces", static_enum="NCIT:C115935|UBERON:0001988")
    )

    assert {unit.ontology: unit.terms for unit in corpus.units} == {
        "ncit": (("NCIT:C115935", "Healthy"),),
        "uberon": (("UBERON:0001988", "feces"),),
    }
    assert corpus.left_out == ()


def test_static_ids_without_lined_up_labels_keep_the_ids():
    corpus = fc.field_corpus(_row(allowedvalues="a|b|c", static_enum="NCIT:C1|NCIT:C2"))

    (unit,) = corpus.units
    assert unit.terms == (("NCIT:C1", ""), ("NCIT:C2", ""))
    assert corpus.left_out == ("allowed values that do not line up with the static ids",)


@pytest.mark.parametrize(
    "row",
    [
        _row(col_class="numeric", dynamic_enum="NCIT:C7057"),  # e.g. age_at_death naming a root
        _row(corpus_type="regexp", allowedvalues="^[0-9]+$"),
        _row(allowedvalues="Male|Female"),  # labels without ontology ids
        _row(dynamic_enum="HANCESTRO:0004"),  # only an ontology the engine cannot fetch
        _row(),
    ],
)
def test_fields_without_a_corpus_the_engine_can_use(row):
    assert fc.field_corpus(row) is None


def _codes(row, column):
    """The OBO ids of a list cell, split and normalized as the engine reads them."""
    from metaharmonizer.knowledge_db.combined_corpus_builder import _split_enum_field, normalize_obo_id

    return [normalize_obo_id(code) for code in _split_enum_field(row.get(column))]


def _check_entry(row, corpus):
    """A dictionary entry's units account for every root and static id it names
    (a unit, or a reason it was left out) and apply its exclusions."""
    from metaharmonizer.knowledge_db.combined_corpus_builder import normalize_obo_id

    from app.engine_adapter.kb_assets import KB_ONTOLOGY_TUPLES

    name = corpus.field
    roots, static, excludes = (_codes(row, column) for column in ("dynamic.enum", "static.enum", "dynamic.enum.exclude"))
    left_out = {reason.split(": ", 1)[0] for reason in corpus.left_out}
    unit_roots = {unit.root for unit in corpus.units if unit.root}
    term_ids = {code for unit in corpus.units for code, _label in unit.terms}
    assert unit_roots <= set(roots) and set(roots) <= unit_roots | left_out, name
    assert term_ids <= set(static) and set(static) <= term_ids | left_out, name
    for unit in corpus.units:
        assert all(fc.ontology_of(code) == unit.ontology for code, _label in unit.terms), name
        if not unit.root:
            continue
        assert set(unit.exclude) == {code for code in excludes if fc.ontology_of(code) == unit.ontology}, name
        assert ("_ex_" in unit.key) == bool(unit.exclude), name
        if unit.official:
            # Only an unexcluded branch of an engine corpus the KB installs reuses it.
            assert unit.official in KB_ONTOLOGY_TUPLES and not unit.exclude and unit.prop == "descendant", name
            assert normalize_obo_id(fc._upstream_corpus_registry()[unit.official]) == unit.root, name


def test_each_installed_dictionary_entry_becomes_its_field_corpus():
    from app.engine_adapter import _schema_registry

    schemas = _schema_registry._discover()
    assert _schema_registry.default_key() in schemas
    for key, schema in schemas.items():
        if not schema["dictionary_path"]:  # a schema without a data dictionary, such as GDC
            assert fc.field_corpora(key) == {}, key
            continue
        rows = fc._dictionary_rows(schema["dictionary_path"])
        assert rows and {"col.name", "dynamic.enum", "static.enum"} <= set(rows[0]), key
        expected = {}
        for row in rows:
            corpus = fc.field_corpus(row)
            if corpus is None:
                # Only a numeric or pattern field, or one naming nothing the KB
                # can build, has no corpus.
                buildable = [
                    code
                    for code in _codes(row, "dynamic.enum") + _codes(row, "static.enum")
                    if fc.ontology_of(code) and code not in fc._UNBUILT_ROOTS
                ]
                assert (
                    not buildable
                    or (row.get("col.class") or "").strip().lower() in fc._NUMERIC_CLASSES
                    or "regexp" in (row.get("corpus.type") or "")
                ), (key, row["col.name"])
                continue
            _check_entry(row, corpus)
            expected[corpus.field.lower()] = corpus
        assert fc.field_corpora(key) == expected, key


def test_exclusions_apply_to_every_root_of_their_ontology_only():
    corpus = fc.field_corpus(
        _row(
            dynamic_enum="NCIT:C12219|NCIT:C13442|MONDO:0000001",
            **{"dynamic.enum.exclude": "NCIT:C34070|NCIT:C21599"},
        )
    )

    body, qualifier, mondo = corpus.units
    assert body.exclude == qualifier.exclude == ("NCIT:C21599", "NCIT:C34070")
    assert "_ex_" in body.key and body.official is None
    assert (mondo.exclude, mondo.key) == ((), "mondo_0000001_descendant")


def test_a_root_of_an_engine_corpus_the_kb_installs_reuses_that_corpus():
    from app.engine_adapter.kb_assets import KB_ONTOLOGY_TUPLES

    registry = fc._upstream_corpus_registry()
    assert set(KB_ONTOLOGY_TUPLES) <= set(registry)
    for corpus_key, root in registry.items():
        (unit,) = fc.field_corpus(_row(dynamic_enum=root)).units
        assert unit.official == (corpus_key if corpus_key in KB_ONTOLOGY_TUPLES else None), corpus_key


def test_a_field_with_roots_and_static_ids_gets_both_layers():
    corpus = fc.field_corpus(_row(dynamic_enum="NCIT:C2991|MONDO:0000001", static_enum="NCIT:C115935"))

    assert [(unit.ontology, unit.root) for unit in corpus.units] == [
        ("ncit", "NCIT:C2991"),
        ("mondo", "MONDO:0000001"),
        ("ncit", ""),
    ]
    assert corpus.units[-1].terms == (("NCIT:C115935", ""),)


def test_dynamic_enum_exclude_hashes_key_disables_official_and_passes_to_builder(monkeypatch):
    # Even for a root that matches an official engine corpus (UBERON:0001062),
    # specifying dynamic.enum.exclude must create a distinct non-official unit
    # and ignore exclusions from unrelated ontology prefixes.
    row_plain = _row(dynamic_enum="UBERON:0001062")
    row_excluded = _row(
        dynamic_enum="UBERON:0001062",
        **{"dynamic.enum.exclude": "UBERON:0000465|NCIT:C21599"},
    )
    plain_unit = fc.field_corpus(row_plain).units[0]
    excl_unit = fc.field_corpus(row_excluded).units[0]

    assert plain_unit.official == ("bodysite", "uberon")
    assert excl_unit.official is None
    assert excl_unit.exclude == ("UBERON:0000465",)
    assert excl_unit.key != plain_unit.key
    assert "_ex_" in excl_unit.key

    # Verify build_unit_records forwards exclude= to CombinedCorpusBuilder.build.
    seen_calls: list[dict] = []

    class FakeBuilder:
        def build(self, *, dynamic_roots, prop, exclude=()):
            seen_calls.append(
                {"dynamic_roots": dynamic_roots, "prop": prop, "exclude": tuple(exclude)}
            )
            return [{"label": "Lung", "obo_id": "UBERON:0002048"}]

    import metaharmonizer.knowledge_db.combined_corpus_builder as ccb

    monkeypatch.setattr(ccb, "CombinedCorpusBuilder", FakeBuilder)
    recs = fc.build_unit_records(excl_unit)
    assert len(recs) == 1
    assert seen_calls == [
        {
            "dynamic_roots": ["UBERON:0001062"],
            "prop": "descendant",
            "exclude": ("UBERON:0000465",),
        }
    ]


@pytest.fixture
def kb(tmp_path, monkeypatch):
    """An empty KB: the data directory and the engine's FAISS directory."""
    from metaharmonizer import _paths

    monkeypatch.setenv("METAHARMONIZER_DATA_DIR", str(tmp_path / "data"))
    faiss_dir = tmp_path / "faiss"
    faiss_dir.mkdir()
    monkeypatch.setattr(_paths, "FAISS_INDEX_DIR", faiss_dir)
    fc.units_dir().mkdir(parents=True)
    return faiss_dir


def _install(faiss_dir, unit, frame):
    """Write a unit as the KB build leaves it: corpus, indexes, manifest entry."""
    frame.to_csv(fc.unit_csv(unit), index=False)
    indexes = fc._index_names(unit, "abcd1234")
    for name in indexes:
        (faiss_dir / name).write_bytes(b"index")
    manifest = fc.read_manifest()
    manifest.setdefault("units", {})[unit.key] = {
        "rows": len(frame),
        "bytes": fc.unit_csv(unit).stat().st_size,
        "corpus_hash": "abcd1234",
        "indexes": indexes,
    }
    (fc.units_dir() / fc.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return [faiss_dir / name for name in indexes]


def test_a_unit_is_installed_only_with_its_built_corpus_and_indexes(kb):
    unit = fc.Unit(key="ncit_c1_descendant", ontology="ncit", root="NCIT:C1")
    assert not fc.installed(unit)

    indexes = _install(kb, unit, pd.DataFrame({"label": ["A"], "obo_id": ["NCIT:C2"]}))
    assert [index.name for index in indexes] == [
        "st_sap_bert_ncit_field_abcd1234.index",
        "st_sap_bert_ncit_field_abcd1234.index.ids.npy",
        "synonym_sap_bert_ncit_field_abcd1234.index",  # the default pipeline's stage 2.5
    ]
    assert fc.installed(unit)

    for index in indexes:
        index.write_bytes(b"")
        assert not fc.installed(unit)
        index.write_bytes(b"index")
    fc.unit_csv(unit).write_text("label,obo_id\nA,NCIT:C2\nB,NCIT:C3\n", encoding="utf-8")
    assert not fc.installed(unit)  # the corpus changed after its build


def test_an_engine_corpus_unit_is_installed_with_that_corpus(monkeypatch):
    from app.engine_adapter import kb_assets

    asked = []
    monkeypatch.setattr(
        kb_assets, "engine_corpus_installed", lambda *tuple_: asked.append(tuple_) or True
    )
    unit = fc.Unit(key="u", ontology="uberon", root="UBERON:0001062", official=("bodysite", "uberon"))

    assert fc.installed(unit)
    assert asked == [("bodysite", "uberon")]


def test_unit_corpora_are_read_verbatim():
    import io

    frame = fc.read_unit(io.StringIO("label,obo_id\nNA,NCIT:C1\nNone,NCIT:C2\n"))
    assert frame["label"].tolist() == ["NA", "None"]


def test_the_concept_tables_get_the_suffix_the_engine_will_use():
    # The engine's own normalization and hash, without constructing it (which
    # would fetch the corpus's concepts).
    import logging

    from metaharmonizer.engine.ontology_mapping_engine import OntoMapEngine
    from metaharmonizer.utils.corpus_hash import compute_corpus_hash

    corpus = pd.DataFrame(
        {
            "label": ["Lung Carcinoma", "Melanoma", "Melanoma", "feces", "NA"],
            "obo_id": ["NCIT:C4878", "NCIT:C3224", "NCIT:C3224", "UBERON:0001988", "NCIT:C1"],
            "iri": ["", "", "", "", ""],
        }
    )
    engine = OntoMapEngine.__new__(OntoMapEngine)
    engine._logger = logging.getLogger("test")
    engine.filter_obsolete = False

    assert fc._engine_corpus_hash(corpus) == compute_corpus_hash(engine._normalize_df(corpus, need_code=True))


def test_a_unit_is_built_whole_or_not_at_all(kb, monkeypatch):
    from metaharmonizer.engine import ontology_mapping_engine

    unit = fc.Unit(key="ncit_c1_descendant", ontology="ncit", root="NCIT:C1")
    monkeypatch.setattr(fc, "FETCH_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(
        fc,
        "build_unit_records",
        lambda unit_: [{"label": "A", "obo_id": "NCIT:C2"}, {"label": "B", "obo_id": "NCIT:C3"}],
    )
    missing = [{"C3"}, set()]  # the first construction left a concept out
    monkeypatch.setattr(fc, "_missing_concepts", lambda engine, unit_: missing.pop(0))
    filled = []
    monkeypatch.setattr(
        fc,
        "_fill_concept_tables",
        lambda unit_, corpus, records: filled.append((corpus["label"].tolist(), len(records))) or "_abcd1234",
    )
    constructed = []

    class Engine:
        def __init__(self, *, corpus_category, query_ls, corpus_df, ontology_source, **options):
            assert not fc.unit_csv(unit).exists()  # the corpus is written last
            assert options == fc.UNIT_ENGINE_KWARGS
            constructed.append(corpus_df["label"].tolist())
            self._corpus_hash = "abcd1234"

        def run(self):
            for name in fc._index_names(unit, "abcd1234"):
                (kb / name).write_bytes(b"index")

    monkeypatch.setattr(ontology_mapping_engine, "OntoMapEngine", Engine)

    entry = fc.build_units([unit])[unit.key]

    assert filled == [(["A", "B"], 2)]  # the concept tables come from the fetched records
    assert constructed == [["A", "B"], ["A", "B"]]
    assert (entry["rows"], entry["corpus_hash"]) == (2, "abcd1234")
    assert fc.installed(unit)
    # Installed: a second build leaves it alone.
    assert fc.build_units([unit])[unit.key] == entry
    assert len(constructed) == 2


def test_a_unit_whose_concepts_cannot_be_fetched_is_not_installed(kb, monkeypatch):
    from metaharmonizer.engine import ontology_mapping_engine

    unit = fc.Unit(key="ncit_c1_descendant", ontology="ncit", root="NCIT:C1")
    monkeypatch.setattr(fc, "FETCH_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(fc, "build_unit_records", lambda unit_: [{"label": "A", "obo_id": "NCIT:C2"}])
    monkeypatch.setattr(fc, "_missing_concepts", lambda engine, unit_: {"C2"})
    monkeypatch.setattr(fc, "_fill_concept_tables", lambda *args: "_abcd1234")

    class Engine:
        def __init__(self, **kwargs):
            self._corpus_hash = "abcd1234"

        def run(self):
            pytest.fail("an incomplete unit must not be indexed")

    monkeypatch.setattr(ontology_mapping_engine, "OntoMapEngine", Engine)

    with pytest.raises(RuntimeError, match="no concept data for 1 code"):
        fc.build_units([unit])
    assert not fc.unit_csv(unit).exists()
    assert not fc.unit_csv(unit).with_suffix(".csv.tmp").exists()
    assert not fc.installed(unit)


def test_a_field_maps_against_each_installed_unit_and_merges_by_score(kb):
    ncit = fc.Unit(key="ncit_u", ontology="ncit", root="NCIT:C7057")
    mondo = fc.Unit(key="mondo_u", ontology="mondo", root="MONDO:0000001")
    unbuilt = fc.Unit(key="efo_u", ontology="efo", root="EFO:0000408")
    _install(kb, ncit, pd.DataFrame({"label": ["Lung Carcinoma", "Melanoma"], "obo_id": ["NCIT:C4878", "NCIT:C3224"]}))
    _install(kb, mondo, pd.DataFrame({"label": ["lung carcinoma", "Melanoma"], "obo_id": ["MONDO:0005138", "MONDO:0005105"]}))
    candidates = {
        "ncit": {"lung ca": ("Lung Carcinoma", 0.80), "melanoma": ("Melanoma", 1.0), "xyz": ("Not Found", 0.0)},
        "mondo": {"lung ca": ("lung carcinoma", 0.92), "melanoma": ("Melanoma", 0.99), "xyz": ("Not Found", 0.0)},
    }
    runs = []

    class Engine:
        def __init__(self, *, corpus_category, query_ls, corpus_df, ontology_source, **options):
            assert corpus_category == fc.UNIT_CATEGORY
            assert options == fc.UNIT_ENGINE_KWARGS
            assert len(corpus_df) == 2
            runs.append(ontology_source)
            self.source, self.queries = ontology_source, query_ls

        def run(self):
            return pd.DataFrame(
                [
                    {"query": q, "match1": candidates[self.source][q][0], "match1_score": candidates[self.source][q][1]}
                    for q in self.queries
                ]
            )

    corpus = fc.FieldCorpus(field="disease", units=(ncit, mondo, unbuilt))
    rows = _ontology._map_with_units(Engine, "disease", corpus, ["lung ca", "melanoma", "xyz"])

    assert runs == ["ncit", "mondo"]  # never the unbuilt unit
    by_value = {row["raw_value"]: row for row in rows}
    # The best-scoring candidate across the units, with its own unit's code.
    assert (by_value["lung ca"]["ontology_term"], by_value["lung ca"]["ontology_id"]) == (
        "lung carcinoma",
        "MONDO:0005138",
    )
    assert by_value["lung ca"]["confidence_score"] == 0.92
    # The same label in two units keeps the higher score and that unit's code.
    assert (by_value["melanoma"]["ontology_term"], by_value["melanoma"]["ontology_id"]) == (
        "Melanoma",
        "NCIT:C3224",
    )
    # No candidate anywhere: an unmapped row.
    assert (by_value["xyz"]["ontology_term"], by_value["xyz"]["ontology_id"]) == (None, None)
    assert all(row["field_name"] == "disease" for row in rows)


def test_a_fields_unit_runs_encode_its_values_once(kb):
    from metaharmonizer.utils.embeddings import shared_encode

    units = tuple(fc.Unit(key=f"uberon_{i}", ontology="uberon", root=f"UBERON:000000{i}") for i in range(3))
    for unit in units:
        _install(kb, unit, pd.DataFrame({"label": ["feces"], "obo_id": ["UBERON:0001988"]}))
    model, runs, encoded = object(), [], []

    class Engine:
        def __init__(self, *, query_ls, **options):
            self.queries = query_ls

        def run(self):
            runs.append(self.queries)
            # Each run encodes its queries the way the engine's stages do.
            shared_encode(model, self.queries, ("st",), lambda: encoded.append(self.queries) or [[0.0]])
            return pd.DataFrame([{"query": q, "match1": "feces", "match1_score": 1.0} for q in self.queries])

    _ontology._map_with_units(Engine, "body_site", fc.FieldCorpus(field="body_site", units=units), ["stool"])

    assert len(runs) == 3
    assert encoded == [["stool"]]  # the later runs reuse the first run's vectors


def test_the_target_schemas_dictionary_routes_before_the_engine_corpora(monkeypatch):
    # cMD's dictionary lists UBERON terms for body_site: they win over the
    # engine corpus the field name would otherwise get.
    unit = fc.Unit(key="uberon_terms", ontology="uberon", terms=(("UBERON:0001988", "feces"),))
    corpus = fc.FieldCorpus(field="body_site", units=(unit,))
    asked = []

    def corpora(key):
        asked.append(key)
        return {"body_site": corpus} if key == "cmd" else {}

    monkeypatch.setattr(_ontology, "runtime_asset_issues", lambda: [])
    monkeypatch.setattr(fc, "field_corpora", corpora)
    monkeypatch.setattr(fc, "installed", lambda unit: True)
    mapped = []
    monkeypatch.setattr(
        _ontology,
        "_map_with_units",
        lambda engine, field, corpus_, values: mapped.append((field, corpus_, values)) or [],
    )

    class Engine:
        def __init__(self, *, corpus_category, query_ls, ontology_source, **options):
            mapped.append((corpus_category, ontology_source, query_ls))
            self.query = query_ls

        def run(self):
            return pd.DataFrame([{"query": q, "match1": q, "match1_score": 1.0} for q in self.query])

    class Pkg:
        OntoMapEngine = Engine

    raw_df = pd.DataFrame({"site": ["stool"], "dx": ["melanoma"]})
    schema = [
        {"raw_column": "site", "matched_field": "body_site"},
        {"raw_column": "dx", "matched_field": "disease"},
    ]
    _, handled = _ontology.map_values_via_engine(Pkg(), raw_df, schema, "cmd")

    assert asked == ["cmd"]
    assert handled == {"body_site", "disease"}
    assert mapped == [("body_site", corpus, ["stool"]), ("disease", "ncit", ["melanoma"])]


def test_an_unknown_target_schema_uses_the_default_schemas_dictionary(monkeypatch):
    from app.engine_adapter import _schema_registry

    asked = []
    monkeypatch.setattr(_ontology, "runtime_asset_issues", lambda: [])
    monkeypatch.setattr(fc, "field_corpora", lambda key: asked.append(key) or {})

    class Pkg:
        OntoMapEngine = object

    _ontology.map_values_via_engine(Pkg(), pd.DataFrame({"x": []}), [], "no-such-schema")

    assert asked == [_schema_registry.default_key()]


def test_an_unreadable_dictionary_leaves_the_engine_corpora(monkeypatch):
    def broken(key):
        raise OSError("dictionary missing")

    monkeypatch.setattr(_ontology, "runtime_asset_issues", lambda: [])
    monkeypatch.setattr(fc, "field_corpora", broken)

    class Engine:
        def __init__(self, *, corpus_category, query_ls, ontology_source, **options):
            self.query = query_ls

        def run(self):
            return pd.DataFrame([{"query": q, "match1": "Melanoma", "match1_score": 1.0} for q in self.query])

    class Pkg:
        OntoMapEngine = Engine

    rows, handled = _ontology.map_values_via_engine(
        Pkg(), pd.DataFrame({"dx": ["melanoma"]}), [{"raw_column": "dx", "matched_field": "disease"}], "cmd"
    )

    assert handled == {"disease"}
    assert rows[0]["ontology_term"] == "Melanoma"


def test_a_field_is_ontology_bearing_when_its_schema_has_an_installed_corpus(monkeypatch):
    unit = fc.Unit(key="ncit_c25464_descendant", ontology="ncit", root="NCIT:C25464")
    monkeypatch.setenv("ENGINE_IMPL", "metaharmonizer")
    monkeypatch.setenv("ONTOLOGY_ENGINE", "1")
    monkeypatch.setattr(
        fc, "field_corpora", lambda key: {"country": fc.FieldCorpus("country", (unit,))} if key == "cmd" else {}
    )
    monkeypatch.setattr(fc, "installed", lambda unit: True)

    assert _ontology.is_ontology_field("country", "cmd")
    assert not _ontology.is_ontology_field("ancestry", "cmd")

    monkeypatch.setattr(fc, "installed", lambda unit: False)
    assert not _ontology.is_ontology_field("country", "cmd")

    monkeypatch.setenv("ONTOLOGY_ENGINE", "0")
    monkeypatch.setattr(fc, "installed", lambda unit: True)
    assert not _ontology.is_ontology_field("country", "cmd")
