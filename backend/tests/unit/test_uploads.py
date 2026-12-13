"""Upload guard tests: byte size (spec §6.4), stored-row caps, file parsing
(off the event loop), and the sample run's target schema."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core.uploads import PayloadTooLargeError, check_upload_size
from app.routers import harmonize as harmonize_router
from app.workers import tasks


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
        tasks._run_pipeline("s1", str(upload), ".csv", str(upload))


def test_worker_rejects_excess_rows(tmp_path, monkeypatch):
    upload = tmp_path / "rows.csv"
    upload.write_text("column\none\ntwo\n", encoding="utf-8")
    monkeypatch.setattr(tasks.settings, "max_upload_mb", 50, raising=False)
    monkeypatch.setattr(tasks.settings, "max_upload_rows", 1, raising=False)

    with pytest.raises(tasks.PermanentJobError, match="2 rows"):
        tasks._run_pipeline("s1", str(upload), ".csv", str(upload))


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
