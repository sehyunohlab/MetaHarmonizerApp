"""Upload guard tests: byte size (spec §6.4), stored-row caps, file parsing
(off the event loop), and the sample run's target schema."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException

from app.core.uploads import PayloadTooLargeError, check_upload_size, read_study_frame
from app.routers import harmonize as harmonize_router
from app.services import engine_proposal_cache, exporter
from app.workers import tasks

# Blank and duplicate headers, a quoted separator, escaped quotes, a quoted
# line break, NA-like cells, a leading space, and numbers/booleans that type
# inference changes.
_STUDY_CSV = (
    ',sex,sex,notes,age,flag\n'
    'P1,F,female,"Smith, Jane",61,TRUE\n'
    'P2,M,,"said ""hi""\nthen left",NA,false\n'
    'P3,null,male,,1.0,\n'
    'P4,F,female, spaced,7,TRUE\n'
)
_STUDY_TSV = (
    '\tsex\tsex\tnotes\tage\tflag\n'
    'P1\tF\tfemale\t"Smith\tJane"\t61\tTRUE\n'
    'P2\tM\t\t"said ""hi""\nthen left"\tNA\tfalse\n'
    'P3\tnull\tmale\t\t1.0\t\n'
    'P4\tF\tfemale\t spaced\t7\tTRUE\n'
)


@pytest.mark.parametrize("name", ["study.csv", "study.tsv", "study.txt", "uploads/STUDY.TSV"])
def test_read_study_frame_parses_like_each_reader_it_replaced(tmp_path, name):
    """Every former copy of the study-file reader, as written before
    read_study_frame, must give the same frame for csv, tsv and txt uploads."""
    path = tmp_path / Path(name).name
    path.write_text(_STUDY_CSV if name.endswith(".csv") else _STUDY_TSV, encoding="utf-8")
    suffix = Path(name).suffix.lower()
    by_suffix = "\t" if suffix in (".tsv", ".txt") else ","
    by_path = "\t" if Path(name).suffix.lower() in (".tsv", ".txt") else ","
    by_key = "\t" if name.lower().endswith((".tsv", ".txt")) else ","
    wanted = {"sex", "notes", "flag"}.__contains__
    old_and_new = [
        # worker, upload shape check, export (typed frame)
        (pd.read_csv(path, sep=by_suffix, low_memory=False), read_study_frame(path, suffix)),
        # worker (cell-value fingerprints)
        (
            pd.read_csv(path, sep=by_suffix, dtype=str, keep_default_na=True),
            read_study_frame(path, suffix, text=True),
        ),
        # export (exact cell text)
        (
            pd.read_csv(path, sep=by_suffix, dtype=str, keep_default_na=False),
            read_study_frame(path, suffix, text=True, keep_default_na=False),
        ),
        # global labeled corpus
        (pd.read_csv(path, sep=by_path, low_memory=False), read_study_frame(path, Path(name).suffix)),
        # column context
        (
            pd.read_csv(path, sep=by_key, usecols=["notes"], dtype=str),
            read_study_frame(path, name, text=True, usecols=["notes"]),
        ),
        # ontology re-run (uploaded text, then inferred values)
        (
            pd.read_csv(path, sep=by_key, usecols=wanted, dtype=str),
            read_study_frame(path, name, text=True, usecols=wanted),
        ),
        (
            pd.read_csv(path, sep=by_key, usecols=wanted, low_memory=False),
            read_study_frame(path, name, usecols=wanted),
        ),
    ]
    for old, new in old_and_new:
        pd.testing.assert_frame_equal(new, old)
    assert list(old_and_new[0][0].columns) == ["Unnamed: 0", "sex", "sex.1", "notes", "age", "flag"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["study.csv", "study.txt"])
async def test_study_readers_still_return_the_old_frames(tmp_path, name):
    path = tmp_path / name
    path.write_text(_STUDY_CSV if name.endswith(".csv") else _STUDY_TSV, encoding="utf-8")
    sep = "," if name.endswith(".csv") else "\t"
    typed = pd.read_csv(path, sep=sep, low_memory=False)
    text = pd.read_csv(path, sep=sep, dtype=str, keep_default_na=True)

    raw_df, columns, fingerprints = tasks._load_study_table(str(path), path.suffix)
    pd.testing.assert_frame_equal(raw_df, typed)
    assert (columns, fingerprints) == engine_proposal_cache.column_signatures_from_df(text)
    pd.testing.assert_frame_equal(harmonize_router._read_shape(path, path.suffix), typed)
    pd.testing.assert_frame_equal(await exporter._load_study_raw_df({"file_path": str(path)}), typed)


def test_upload_size_within_limit_ok():
    check_upload_size(5 * 1024 * 1024, max_mb=50)  # no raise


def test_upload_size_over_limit_raises_413():
    with pytest.raises(PayloadTooLargeError) as ei:
        check_upload_size(60 * 1024 * 1024, max_mb=50)
    assert ei.value.status_code == 413
    assert ei.value.details["limit_bytes"] == 50 * 1024 * 1024


def test_worker_rejects_oversized_stored_upload(tmp_path, monkeypatch):
    upload = tmp_path / "large.csv"
    upload.write_text("column\nvalue\n", encoding="utf-8")
    monkeypatch.setattr(tasks.settings, "max_upload_mb", 0, raising=False)

    with pytest.raises(tasks.PermanentJobError, match="exceeding"):
        tasks._load_study_table(str(upload), ".csv")


def test_worker_rejects_excess_rows(tmp_path, monkeypatch):
    upload = tmp_path / "rows.csv"
    upload.write_text("column\none\ntwo\n", encoding="utf-8")
    monkeypatch.setattr(tasks.settings, "max_upload_mb", 50, raising=False)
    monkeypatch.setattr(tasks.settings, "max_upload_rows", 1, raising=False)

    with pytest.raises(tasks.PermanentJobError, match="2 rows"):
        tasks._load_study_table(str(upload), ".csv")


@pytest.mark.asyncio
async def test_upload_is_parsed_off_the_event_loop(tmp_path, monkeypatch):
    upload = tmp_path / "rows.csv"
    upload.write_text("column\none\ntwo\n", encoding="utf-8")
    monkeypatch.setattr(harmonize_router.settings, "max_upload_rows", 1, raising=False)

    async def resolve_schema(*_args):
        return None, upload

    monkeypatch.setattr(harmonize_router, "_resolve_schema", resolve_schema)
    parsed_on_loop: list[bool] = []
    read_shape = harmonize_router._read_shape

    def spy(*args):
        parsed_on_loop.append(threading.current_thread() is threading.main_thread())
        return read_shape(*args)

    monkeypatch.setattr(harmonize_router, "_read_shape", spy)

    with pytest.raises(HTTPException) as exc:
        await harmonize_router._submit_harmonize(
            db_session=object(),
            user=SimpleNamespace(id=5, is_anonymous=False),
            filename="rows.csv",
            save_path=upload,
            study_id="rows_1",
            suffix=".csv",
            content_sha256="abc",
            mode="schema",
            schema_version_id=None,
            onto_cols=[],
            target_schema=None,
            no_egress=True,
        )

    assert exc.value.status_code == 413  # 2 rows over the cap of 1
    assert parsed_on_loop == [False]
    assert not upload.exists()


def test_retry_delay_is_exponential(monkeypatch):
    monkeypatch.setattr(tasks.settings, "job_retry_delay_sec", 30, raising=False)

    assert tasks.retry_delay_sec(1) == 30
    assert tasks.retry_delay_sec(2) == 60


def test_upload_with_data_rows_is_read(tmp_path):
    upload = tmp_path / "cohort.tsv"
    upload.write_bytes(b"sex\tage\nFemale\t61\n")

    assert len(harmonize_router._read_shape(upload, ".tsv")) == 1


@pytest.mark.parametrize(
    ("content", "status", "message"),
    [
        (b"sex,age,site\n", 400, "column names but no data rows"),
        (b"sex,age,site\nF,61,lung\nM,\"47,colon\nF,55,skin\n", 422, 'Line 3 opens a quote (")'),
        (b"sex,age,site\nF,61,lung\n\nM,47,colon,extra\n", 422, "Line 4 has 4 fields but the header has 3"),
        (b"", 422, "The file is empty."),
        ("sex,site\nF,caf\xe9\n".encode("latin-1"), 422, "isn't UTF-8"),
    ],
)
def test_unusable_upload_is_rejected_with_a_readable_reason(tmp_path, content, status, message):
    upload = tmp_path / "cohort.csv"
    upload.write_bytes(content)

    with pytest.raises(HTTPException) as exc:
        harmonize_router._read_shape(upload, ".csv")

    assert exc.value.status_code == status
    assert message in exc.value.detail
    assert "Error tokenizing" not in exc.value.detail


@pytest.mark.asyncio
async def test_sample_run_uses_the_chosen_target_and_rejects_unknown_ones(tmp_path, monkeypatch):
    submitted: dict = {}

    async def _capacity():
        return True

    async def _submit(**kwargs):
        submitted.update(kwargs)
        return "accepted"

    monkeypatch.setattr(harmonize_router, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(harmonize_router, "has_capacity", _capacity)
    monkeypatch.setattr(harmonize_router, "_submit_harmonize", _submit)

    async def run(target_schema: str):
        return await harmonize_router.harmonize_public_sample(
            "microbiome_demo",
            mode="schema",
            target_schema=target_schema,
            no_egress=True,
            user=SimpleNamespace(id=1, is_anonymous=True),
            db_session=object(),
        )

    assert await run("gdc") == "accepted"
    assert submitted["target_schema"] == "gdc"

    submitted.clear()
    with pytest.raises(HTTPException) as exc:
        await run("not_a_schema")
    assert exc.value.status_code == 400
    assert submitted == {}
