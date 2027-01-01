"""Sprint-4 tests: job_runs lifecycle, cancel flags, job endpoints.

Avoids importing the harmonize router (pandas) so it runs in the lightweight
test venv. Skips gracefully if Postgres/Redis are down.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import AuditEvent, JobFailure, JobRun, Study, User

from _authflow import register_and_login

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def env(database_url, monkeypatch):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")

    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    import app.core.redis as redis_mod

    redis_mod._client = None
    try:
        await redis_mod.get_redis().ping()
    except Exception:
        await engine.dispose()
        pytest.skip("dev Redis not reachable")

    domain = f"t{uuid.uuid4().hex[:8]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)

    from fastapi import FastAPI
    from app.core.middleware import install_observability
    from app.routers import auth, jobs

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)
    app.include_router(jobs.router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    yield make_client, domain

    async with db_session.SessionLocal() as s:
        await s.execute(sa.delete(JobFailure))
        await s.execute(sa.delete(JobRun).where(JobRun.study_id.like("jobtest_%")))
        await s.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await s.commit()
    await engine.dispose()
    redis_mod._client = None


# ── job_runs lifecycle ────────────────────────────────────────────────────────
async def test_job_lifecycle_success(env):
    from app.repositories import jobs as jobs_repo

    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as s:
        job = await jobs_repo.create_job(s, study_id=study_id, kind="harmonize")
        assert job.state == "queued" and job.attempt == 0
        await jobs_repo.mark_running(s, job)
        assert job.state == "running" and job.attempt == 1
        await jobs_repo.mark_succeeded(s, job)
        assert job.state == "succeeded" and job.finished_at is not None
        await s.commit()


async def test_job_failure_dead_letters_after_retries(env):
    from app.repositories import jobs as jobs_repo

    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as s:
        job = await jobs_repo.create_job(s, study_id=study_id, kind="harmonize")
        await jobs_repo.mark_running(s, job)
        await jobs_repo.mark_failed(
            s, job, error_code="ENGINE_ERROR", error_message="boom", dead_letter=True
        )
        await s.commit()
        jid = job.id

    async with db_session.SessionLocal() as s:
        dl = await s.scalar(sa.select(JobFailure).where(JobFailure.job_run_id == jid))
        assert dl is not None and dl.error_code == "ENGINE_ERROR"


async def test_job_retry_returns_to_queue(env):
    from app.repositories import jobs as jobs_repo

    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as s:
        job = await jobs_repo.create_job(s, study_id=study_id, kind="harmonize")
        await jobs_repo.mark_running(s, job)
        await jobs_repo.mark_retrying(
            s, job, error_code="ENGINE_ERROR", error_message="transient"
        )
        await s.commit()
        assert job.state == "queued"
        assert job.attempt == 1
        assert job.finished_at is None


async def test_latest_for_study(env):
    from app.repositories import jobs as jobs_repo

    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as s:
        await jobs_repo.create_job(s, study_id=study_id, kind="harmonize")
        await s.commit()
        latest = await jobs_repo.latest_for_study(s, study_id)
        assert latest is not None and latest.study_id == study_id


async def test_active_job_count_is_owner_scoped(env):
    from app.db.models import Study
    from app.repositories import studies as studies_repo

    make_client, domain = env
    async with make_client() as c:
        first = await register_and_login(c, f"quota1@{domain}")
        second = await register_and_login(c, f"quota2@{domain}")

    prefix = f"jobtest_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as s:
        s.add_all(
            [
                Study(
                    id=f"{prefix}_queued",
                    name="queued",
                    status="queued",
                    owner_id=first["user"]["id"],
                ),
                Study(
                    id=f"{prefix}_review",
                    name="review",
                    status="review",
                    owner_id=first["user"]["id"],
                ),
                Study(
                    id=f"{prefix}_other",
                    name="other",
                    status="processing",
                    owner_id=second["user"]["id"],
                ),
            ]
        )
        await s.commit()
        count = await studies_repo.lock_and_count_active_for_owner(
            s, first["user"]["id"]
        )
        assert count == 1


async def test_job_quota_waits_for_the_run_that_frees_a_slot(env):
    from app.repositories import jobs as jobs_repo

    now = datetime.now(timezone.utc)

    def run(owner_id: int, hours_ago: int, state: str, started: bool = True) -> JobRun:
        created = now - timedelta(hours=hours_ago)
        return JobRun(
            owner_id=owner_id,
            kind="harmonize",
            state=state,
            created_at=created,
            started_at=created if started else None,
        )

    async with db_session.SessionLocal() as s:
        s.add_all(
            [
                run(1, 25, "succeeded"),  # left the 24-hour window
                run(1, 23, "succeeded"),
                run(1, 5, "running"),
                run(1, 4, "cancelled", started=False),
                run(1, 3, "failed"),
                run(1, 1, "queued", started=False),
                run(2, 1, "succeeded"),  # another account
            ]
        )
        await s.commit()
        free, full, lowered, shorter = [
            await jobs_repo.quota_wait_seconds(s, 1, limit=limit, window_hours=hours)
            for limit, hours in ((6, 24), (5, 24), (2, 24), (4, 10))
        ]

    # Five runs count. A quota of five waits for the 23-hour-old one, and a quota
    # lowered to two for the second newest. Four of them are in a 10-hour window.
    assert free == 0
    assert full == pytest.approx(1 * 3600, abs=60)
    assert lowered == pytest.approx(21 * 3600, abs=60)
    assert shorter == pytest.approx(5 * 3600, abs=60)


async def test_job_quota_window_keeps_its_length_across_a_clock_change(env, monkeypatch):
    from app.repositories import jobs as jobs_repo

    class AfterTheClocksWentForward(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 3, 14, 16, tzinfo=timezone.utc)

    monkeypatch.setattr(jobs_repo, "datetime", AfterTheClocksWentForward)
    async with db_session.SessionLocal() as s:
        # A managed database may keep local time, where that day has 23 hours.
        await s.execute(sa.text("SET LOCAL TimeZone = 'America/New_York'"))
        created = AfterTheClocksWentForward.now() - timedelta(hours=23, minutes=30)
        s.add(JobRun(owner_id=1, kind="harmonize", created_at=created))
        await s.flush()
        assert await jobs_repo.quota_wait_seconds(s, 1, limit=1, window_hours=24) == 1800


async def test_arq_worker_uses_exponential_retry_delay(monkeypatch):
    from arq import Retry
    from app.workers import arq_worker

    async def fail(**_kwargs):
        raise arq_worker.RetryableJobError("transient", attempt=2)

    monkeypatch.setattr(arq_worker, "run_harmonize", fail)
    monkeypatch.setattr(arq_worker.settings, "job_retry_delay_sec", 30, raising=False)

    with pytest.raises(Retry) as exc:
        await arq_worker.harmonize_job({})
    assert exc.value.defer_score == 60_000


# ── timeouts, cancellation and the stale-job reaper ──────────────────────────
async def _seed_job(
    study_id: str,
    *,
    study_status: str = "queued",
    state: str = "queued",
    attempt: int = 0,
    started_at: datetime | None = None,
    created_at: datetime | None = None,
) -> int:
    async with db_session.SessionLocal() as s:
        s.add(Study(id=study_id, name=study_id, status=study_status))
        job = JobRun(
            study_id=study_id, kind="harmonize", state=state, attempt=attempt, started_at=started_at
        )
        if created_at is not None:
            job.created_at = created_at
        s.add(job)
        await s.commit()
        return job.id


async def _outcome(job_id: int) -> tuple[str, str, int]:
    """(job state, study status, dead-letter rows) for one seeded job."""
    async with db_session.SessionLocal() as s:
        job = await s.get(JobRun, job_id)
        study = await s.get(Study, job.study_id)
        dead = await s.scalar(
            sa.select(sa.func.count()).select_from(JobFailure).where(JobFailure.job_run_id == job_id)
        )
        return job.state, study.status, dead


@pytest.fixture
def hung_pipeline(env, monkeypatch, tmp_path):
    """run_harmonize against the test DB with an engine pipeline that blocks."""
    from app.workers import tasks

    upload = tmp_path / "study.csv"
    upload.write_text("SEX\nMale\n")
    started, release = threading.Event(), threading.Event()

    def blocked_pipeline(*_args, **_kwargs):
        started.set()
        release.wait(10)

    monkeypatch.setattr(tasks, "SessionLocal", db_session.SessionLocal)
    monkeypatch.setattr(tasks, "_run_pipeline", blocked_pipeline)

    def run(job_id: int, study_id: str):
        return tasks.run_harmonize(
            job_id=job_id,
            study_id=study_id,
            file_path=str(upload),
            suffix=".csv",
            curated_path=str(upload),
            mode="schema",
        )

    yield run, started
    release.set()


async def test_job_fails_cleanly_before_the_hard_timeout(env, hung_pipeline, monkeypatch):
    from app.core.settings import JOB_FAILURE_MARGIN_SEC
    from app.workers import tasks

    run, _started = hung_pipeline
    # The job must fail itself 1 s after it starts, JOB_FAILURE_MARGIN_SEC before arq would.
    monkeypatch.setattr(
        tasks.settings, "job_hard_timeout_sec", JOB_FAILURE_MARGIN_SEC + 1, raising=False
    )
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    job_id = await _seed_job(study_id)

    await run(job_id, study_id)  # returns: a timeout is permanent, not retried

    assert await _outcome(job_id) == ("failed", "failed", 1)
    async with db_session.SessionLocal() as s:
        assert "time limit" in (await s.get(JobRun, job_id)).error_message


async def test_an_engine_thread_past_the_deadline_cannot_change_the_jobs_progress(
    env, monkeypatch, tmp_path
):
    from app.core.jobs import JobCancelled, get_snapshot
    from app.core.settings import JOB_FAILURE_MARGIN_SEC
    from app.workers import tasks

    upload = tmp_path / "study.csv"
    upload.write_text("SEX\nMale\n")
    reported, release, finished = threading.Event(), threading.Event(), threading.Event()
    late: list[BaseException] = []

    def slow_pipeline(*_args, progress, **_kwargs):
        progress("ontology", "Resolving ontology terms (1 of 2 fields)", 62)
        reported.set()
        release.wait(30)  # until the job has stopped waiting for this thread
        try:
            progress("ontology", "Resolving ontology terms (2 of 2 fields)", 90)
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
            late.append(exc)
        finished.set()

    monkeypatch.setattr(tasks, "SessionLocal", db_session.SessionLocal)
    monkeypatch.setattr(tasks, "_run_pipeline", slow_pipeline)
    # The job's deadline is 3 s after it starts: time for its setup before the first report.
    monkeypatch.setattr(
        tasks.settings, "job_hard_timeout_sec", JOB_FAILURE_MARGIN_SEC + 3, raising=False
    )
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    job_id = await _seed_job(study_id)

    job = asyncio.create_task(
        tasks.run_harmonize(
            job_id=job_id, study_id=study_id, file_path=str(upload), suffix=".csv",
            curated_path=str(upload), mode="schema",
        )
    )
    assert await asyncio.to_thread(reported.wait, 10)
    assert (await get_snapshot(study_id))["message"] == "Resolving ontology terms (1 of 2 fields)"

    await job  # fails on its deadline while the engine thread waits
    release.set()
    assert await asyncio.to_thread(finished.wait, 10)
    assert (await get_snapshot(study_id))["type"] == "failed"
    assert [type(exc) for exc in late] == [JobCancelled]


@pytest.mark.parametrize(
    ("job_mode", "prior_attempts", "expected"),
    [
        ("queue", 2, ("failed", "failed", 1)),  # last try: arq never re-runs it
        ("inline", 0, ("failed", "failed", 1)),  # inline mode never re-runs
        ("queue", 0, ("running", "processing", 0)),  # worker shutdown: arq re-runs it
    ],
)
async def test_cancelled_attempt_is_terminal_unless_arq_reruns_it(
    env, hung_pipeline, monkeypatch, job_mode, prior_attempts, expected
):
    from app.workers import tasks

    run, started = hung_pipeline
    monkeypatch.setattr(tasks.settings, "job_mode", job_mode, raising=False)
    monkeypatch.setattr(tasks.settings, "job_max_attempts", 3, raising=False)
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    job_id = await _seed_job(study_id, attempt=prior_attempts)

    task = asyncio.create_task(run(job_id, study_id))
    while not started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()  # a worker shutdown, long before the job's own deadline
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await _outcome(job_id) == expected


async def test_cancel_after_the_job_deadline_is_terminal_on_an_earlier_attempt(
    env, hung_pipeline, monkeypatch
):
    from app.core.settings import JOB_FAILURE_MARGIN_SEC
    from app.workers import tasks

    run, _started = hung_pipeline
    saving = asyncio.Event()

    def quick_pipeline(*_args, **_kwargs):
        return {
            "schema_results": [], "onto_results": [], "cache_schema_results": [],
            "mode": "schema", "columns": 0, "rows": 1, "ontology_values": 0,
            "schema_cache_hit": False, "ontology_cache_hit": False,
        }

    async def slow_save(*_args, **_kwargs):
        saving.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(tasks, "_run_pipeline", quick_pipeline)
    monkeypatch.setattr(tasks.proposal_repo, "upsert_many", slow_save)
    monkeypatch.setattr(tasks.settings, "job_mode", "queue", raising=False)
    monkeypatch.setattr(tasks.settings, "job_max_attempts", 3, raising=False)
    # The job's own deadline is 3 s after it starts.
    monkeypatch.setattr(
        tasks.settings, "job_hard_timeout_sec", JOB_FAILURE_MARGIN_SEC + 3, raising=False
    )
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    job_id = await _seed_job(study_id)  # this run is attempt 1 of 3

    task = asyncio.create_task(run(job_id, study_id))
    await asyncio.wait_for(saving.wait(), 10)  # the pipeline finished in time...
    await asyncio.sleep(3.2)  # ...but saving its results overran the deadline
    task.cancel()  # arq's hard timeout: arq never re-runs this job
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await _outcome(job_id) == ("failed", "failed", 1)


async def test_cancel_still_propagates_when_recording_the_failure_fails(
    env, hung_pipeline, monkeypatch
):
    from app.workers import tasks

    run, started = hung_pipeline
    monkeypatch.setattr(tasks.settings, "job_mode", "inline", raising=False)

    async def db_down(*_args, **_kwargs):
        raise ConnectionError("database unavailable")

    monkeypatch.setattr(tasks, "_record_failure", db_down)
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    job_id = await _seed_job(study_id)

    task = asyncio.create_task(run(job_id, study_id))
    while not started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await _outcome(job_id) == ("running", "processing", 0)  # left for the reaper


async def test_reaper_fails_jobs_arq_will_never_finish(env, monkeypatch):
    from app.workers import tasks

    monkeypatch.setattr(tasks, "SessionLocal", db_session.SessionLocal)
    now = datetime.now(timezone.utc)
    stale = now - timedelta(seconds=tasks.settings.job_hard_timeout_sec + 3600)
    expired = now - timedelta(days=2)  # arq drops jobs not started within a day
    prefix = f"jobtest_{uuid.uuid4().hex[:8]}"
    lost = await _seed_job(
        f"{prefix}_lost", study_status="processing", state="running", attempt=1, started_at=stale
    )
    reviewable = await _seed_job(
        f"{prefix}_review", study_status="review", state="running", attempt=1, started_at=stale
    )
    dropped = await _seed_job(f"{prefix}_dropped", created_at=expired)
    live = await _seed_job(
        f"{prefix}_live", study_status="processing", state="running", attempt=1, started_at=now
    )
    waiting = await _seed_job(f"{prefix}_waiting")

    assert await tasks.reap_stale_jobs() == 3

    assert await _outcome(lost) == ("failed", "failed", 1)
    assert await _outcome(reviewable) == ("failed", "review", 1)
    assert await _outcome(dropped) == ("failed", "failed", 1)
    assert await _outcome(live) == ("running", "processing", 0)
    assert await _outcome(waiting) == ("queued", "queued", 0)
    async with db_session.SessionLocal() as s:
        reaped = set(
            await s.scalars(sa.select(AuditEvent.study_id).where(AuditEvent.action == "job.failed"))
        )
    assert reaped == {f"{prefix}_lost", f"{prefix}_review", f"{prefix}_dropped"}


async def test_final_failure_and_cancellation_are_audited_for_the_owner(
    env, hung_pipeline, monkeypatch
):
    from app.core import jobs as jobcore
    from app.workers import tasks

    run, _started = hung_pipeline
    _make_client, domain = env
    async with db_session.SessionLocal() as s:
        owner = User(email=f"owner@{domain}", name="owner", role="curator", is_active=True)
        s.add(owner)
        await s.commit()
        owner_id = owner.id

    def unreadable(*_args, **_kwargs):
        raise tasks.PermanentJobError("unreadable upload")

    def flaky(*_args, **_kwargs):
        raise RuntimeError("engine hiccup")

    monkeypatch.setattr(tasks.settings, "job_max_attempts", 3, raising=False)
    prefix = f"jobtest_{uuid.uuid4().hex[:8]}"
    failed, retried, cancelled = (f"{prefix}_{name}" for name in ("failed", "retried", "cancelled"))
    job_ids = {sid: await _seed_job(sid) for sid in (failed, retried, cancelled)}
    async with db_session.SessionLocal() as s:
        await s.execute(
            sa.update(Study).where(Study.id.like(f"{prefix}_%")).values(owner_id=owner_id)
        )
        await s.commit()

    monkeypatch.setattr(tasks, "_run_pipeline", unreadable)
    await run(job_ids[failed], failed)
    monkeypatch.setattr(tasks, "_run_pipeline", flaky)
    with pytest.raises(tasks.RetryableJobError):
        await run(job_ids[retried], retried)
    await jobcore.request_cancel(cancelled)
    await run(job_ids[cancelled], cancelled)

    async def audited(study_id: str) -> list[tuple]:
        async with db_session.SessionLocal() as s:
            rows = await s.scalars(sa.select(AuditEvent).where(AuditEvent.study_id == study_id))
            return [(row.action, row.actor_id, row.details) for row in rows]

    assert await audited(failed) == [(
        "job.failed",
        owner_id,
        {
            "actor_kind": "system", "job_id": job_ids[failed], "attempt": 1,
            "error_code": "ENGINE_ERROR",
        },
    )]
    assert await audited(retried) == []  # another attempt is still due
    assert await audited(cancelled) == [(
        "job.cancelled",
        owner_id,
        {"actor_kind": "system", "job_id": job_ids[cancelled], "attempt": 1},
    )]


async def test_harmonize_completion_is_recorded_as_the_engines_work(env, monkeypatch, tmp_path):
    from app.workers import tasks

    upload = tmp_path / "study.csv"
    upload.write_text("SEX\nMale\n")

    def quick_pipeline(*_args, **_kwargs):
        return {
            "schema_results": [], "onto_results": [], "cache_schema_results": [],
            "mode": "schema", "columns": 0, "rows": 1, "ontology_values": 0,
            "schema_cache_hit": False, "ontology_cache_hit": False,
        }

    monkeypatch.setattr(tasks, "SessionLocal", db_session.SessionLocal)
    monkeypatch.setattr(tasks, "_run_pipeline", quick_pipeline)
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    job_id = await _seed_job(study_id)

    await tasks.run_harmonize(
        job_id=job_id, study_id=study_id, file_path=str(upload), suffix=".csv",
        curated_path=str(upload), mode="schema",
    )

    assert (await _outcome(job_id))[0] == "succeeded"
    async with db_session.SessionLocal() as s:
        details = await s.scalar(
            sa.select(AuditEvent.details).where(
                AuditEvent.study_id == study_id, AuditEvent.action == "harmonize.completed"
            )
        )
    assert details["actor_kind"] == "engine"


async def test_finished_jobs_are_neither_rerun_nor_failed_again(env, hung_pipeline):
    from app.workers import tasks

    run, started = hung_pipeline
    prefix = f"jobtest_{uuid.uuid4().hex[:8]}"
    reaped = await _seed_job(f"{prefix}_reaped", study_status="failed", state="failed", attempt=1)
    done = await _seed_job(f"{prefix}_done", study_status="review", state="succeeded", attempt=3)

    await run(reaped, f"{prefix}_reaped")  # arq re-running a job the reaper failed
    await tasks._record_failure(done, f"{prefix}_done", 3, "cancelled", exhausted=True)

    assert not started.is_set()
    assert await _outcome(reaped) == ("failed", "failed", 0)
    assert await _outcome(done) == ("succeeded", "review", 0)


async def test_worker_runs_learned_schema_rules_only_within_the_runs_ontology_scope(
    env, monkeypatch, tmp_path
):
    from app.repositories import learned_decisions as ld_repo
    from app.services import learned_apply
    from app.workers import tasks

    _make_client, domain = env
    # A column no other test uploads, so their cached proposals can't change this run.
    column = f"col_{uuid.uuid4().hex[:8]}"
    upload = tmp_path / "study.csv"
    upload.write_text(f"{column}\nMale\n")
    remapped: list[str] = []

    def schema_pipeline(*_args, **_kwargs):
        return {
            "schema_results": [{"raw_column": column, "matched_field": "notes"}],
            "onto_results": [], "cache_schema_results": [],
            "mode": "both", "columns": 1, "rows": 1, "ontology_values": 0,
            "schema_cache_hit": False, "ontology_cache_hit": False,
        }

    async def record_rerun(_db, **kwargs):
        remapped.append(kwargs["raw_column"])

    monkeypatch.setattr(tasks, "SessionLocal", db_session.SessionLocal)
    monkeypatch.setattr(tasks, "_run_pipeline", schema_pipeline)
    monkeypatch.setattr(learned_apply, "rerun_column_ontology", record_rerun)
    async with db_session.SessionLocal() as s:
        owner = User(email=f"rules@{domain}", name="rules", role="curator",
                     is_active=True, email_verified=True, password_hash="x")
        s.add(owner)
        await s.flush()
        await ld_repo.record_personal(
            s, owner_id=owner.id, kind="schema", source_key=ld_repo.schema_key(column),
            decision="accept", target_field="sex",
        )
        await s.commit()
        owner_id = owner.id

    async def remapped_columns(mode: str, ontology_columns: list[str] | None) -> list[str]:
        study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
        job_id = await _seed_job(study_id)
        remapped.clear()
        await tasks.run_harmonize(
            job_id=job_id, study_id=study_id, file_path=str(upload), suffix=".csv",
            curated_path=str(upload), owner_id=owner_id, mode=mode,
            ontology_columns=ontology_columns,
        )
        assert (await _outcome(job_id))[0] == "succeeded"
        return list(remapped)

    # The rule re-maps its column's values only where the run's ontology pass would.
    assert await remapped_columns("schema", None) == []
    assert await remapped_columns("both", ["another column"]) == []
    assert await remapped_columns("both", [column]) == [column]
    assert await remapped_columns("both", None) == [column]


# ── cancel flags ──────────────────────────────────────────────────────────────
async def test_cancel_flag_roundtrip(env):
    from app.core import jobs as jobcore

    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    assert await jobcore.is_cancelled(study_id) is False
    await jobcore.request_cancel(study_id)
    assert await jobcore.is_cancelled(study_id) is True
    await jobcore.clear_cancel(study_id)
    assert await jobcore.is_cancelled(study_id) is False


async def test_job_status_endpoint(env):
    from app.core import jobs as jobcore
    from app.repositories import jobs as jobs_repo
    from app.db.models import Study

    make_client, domain = env
    study_id = f"jobtest_{uuid.uuid4().hex[:8]}"
    async with make_client() as c:
        reg = await register_and_login(c, f"js@{domain}")
        tok = reg["access_token"]
        # job_status is owner-scoped, so seed a study owned by this user.
        async with db_session.SessionLocal() as s:
            s.add(Study(id=study_id, name="job", status="queued",
                        file_path=None, owner_id=reg["user"]["id"]))
            await s.flush()
            await jobs_repo.create_job(s, study_id=study_id, kind="harmonize")
            await s.commit()
        await jobcore.publish_progress(study_id, {"stage": "schema", "pct": 30})
        r = await c.get(f"/api/v1/jobs/{study_id}", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 200
        assert r.json()["state"] == "queued"
        assert r.json()["progress"] == {"study_id": study_id, "stage": "schema", "pct": 30}
