"""The 4799218c78c3 data migration re-keys promotion dismissals stored before
target-schema scoping, so the candidates they dismissed stay out of the queue.

Runs on a throwaway database: migrate to the revision before it, store
dismissals with the pre-scoping key next to the personal decisions they
dismissed (one with a target code d7e8f9a0b1c2 corrected after the key was
made), migrate to head, and read the promotion queue. Skipped if Postgres is
unreachable.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.repositories import learned_decisions as ld_repo

pytestmark = pytest.mark.asyncio

BACKEND = Path(__file__).resolve().parents[2]
DBNAME = "mh_dismissal_rekey_test"
BEFORE = "e8f9a0b1c2d3"


def _sync_dsn(url: str) -> str:
    return url.replace("+asyncpg", "")


async def _admin_exec(base_url: str, sql: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(_sync_dsn(base_url).rsplit("/", 1)[0] + "/postgres")
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


def _alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND),
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
    )


def _pre_scoping_key(*candidate: str | None) -> str:
    return hashlib.sha256(
        json.dumps(list(candidate), ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


async def test_dismissals_from_before_scoping_keep_hiding_their_candidates(database_url):
    import asyncpg

    try:
        conn = await asyncpg.connect(_sync_dsn(database_url), timeout=3)
        await conn.close()
    except Exception:
        pytest.skip("dev Postgres not reachable (run scripts/dev_services.ps1 start)")

    throwaway = f"{database_url.rsplit('/', 1)[0]}/{DBNAME}"
    await _admin_exec(database_url, f'DROP DATABASE IF EXISTS "{DBNAME}"')
    await _admin_exec(database_url, f'CREATE DATABASE "{DBNAME}"')
    try:
        up = _alembic(throwaway, "upgrade", BEFORE)
        assert up.returncode == 0, up.stderr

        conn = await asyncpg.connect(_sync_dsn(throwaway))
        try:
            alice, bob = [
                await conn.fetchval(
                    "INSERT INTO users (email, role) VALUES ($1, 'curator') RETURNING id", email
                )
                for email in ("alice@example.com", "bob@example.com")
            ]
            personal = [
                # (owner, target schema, kind, source key, field, term, code); all accepted
                (alice, "cbioportal", "schema", "gender", "sex", None, None),
                (bob, "", "schema", "gender", "sex", None, None),
                (alice, "gdc", "ontology", "country::usa", None, "United States", "NCIT:C17234"),
                (alice, "cbioportal", "schema", "bmi", "bmi", None, None),
                (alice, "cbioportal", "schema", "age", "age_at_diagnosis", None, None),
            ]
            for row in personal:
                await conn.execute(
                    "INSERT INTO learned_decisions (scope, owner_id, target_schema, kind,"
                    " source_key, decision, target_field, target_term, target_id)"
                    " VALUES ('personal', $1, $2, $3, $4, 'accept', $5, $6, $7)",
                    *row,
                )
            dismissals = [
                # (kind, source key, field, term, code, key); the key predates scoping
                ("schema", "gender", "sex", None, None,
                 _pre_scoping_key("schema", "gender", "accept", "sex", None, None)),
                ("ontology", "country::usa", None, "United States", "NCIT:C17234",
                 _pre_scoping_key(
                     "ontology", "country::usa", "accept", None, "United States", "NCIT:C17233"
                 )),
                ("schema", "bmi", "bmi", None, None,
                 ld_repo.candidate_key(
                     kind="schema", target_schema="cbioportal", source_key="bmi",
                     decision="accept", target_field="bmi",
                 )),
            ]
            for kind, source_key, field, term, code, key in dismissals:
                await conn.execute(
                    "INSERT INTO learned_decision_dismissals (candidate_key, kind, target_schema,"
                    " source_key, decision, target_field, target_term, target_id)"
                    " VALUES ($1, $2, $3, $4, 'accept', $5, $6, $7)",
                    key, kind, "cbioportal" if source_key == "bmi" else "",
                    source_key, field, term, code,
                )
        finally:
            await conn.close()

        up = _alembic(throwaway, "upgrade", "head")
        assert up.returncode == 0, up.stderr

        engine = create_async_engine(throwaway, poolclass=sa.pool.NullPool)
        try:
            async with AsyncSession(engine) as s:
                queue = await ld_repo.promotion_candidates(s)
                stored = (
                    await s.execute(
                        sa.text(
                            "SELECT target_schema, source_key FROM learned_decision_dismissals"
                        )
                    )
                ).all()
        finally:
            await engine.dispose()
        assert [(c["target_schema"], c["source_key"]) for c in queue] == [("cbioportal", "age")]
        assert sorted(map(tuple, stored)) == [
            ("", "country::usa"),
            ("", "gender"),
            ("cbioportal", "bmi"),
            ("cbioportal", "gender"),
            ("gdc", "country::usa"),
        ]
    finally:
        await _admin_exec(
            database_url,
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE datname = '{DBNAME}' AND pid <> pg_backend_pid()",
        )
        await _admin_exec(database_url, f'DROP DATABASE IF EXISTS "{DBNAME}"')
