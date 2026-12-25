"""Export preview endpoint: harmonized CSV vs. original upload (owner-scoped).

Skipped if Postgres is down.
"""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
from contextlib import contextmanager

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import AuditEvent, Mapping, OntologyMapping, Study, User

from _authflow import register_and_login

pytestmark = pytest.mark.asyncio

UPLOAD = (
    "sample,gender,age,notes\n"
    "S1,F,51,=cmd\n"
    "S2,M,,fine\n"
    "S3,F,7,NA\n"
)


class _FakeStorage:
    def __init__(self, files):
        self.files = files

    def exists(self, key):
        return key in self.files

    @contextmanager
    def local(self, key):
        yield self.files[key]


@pytest.fixture
async def env(database_url, monkeypatch, tmp_path):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")

    db_session.engine = engine
    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    import app.core.redis as redis_mod

    redis_mod._client = None

    domain = f"t{uuid.uuid4().hex[:8]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)
    monkeypatch.setattr(settings_mod.settings, "auth_mode", "jwt", raising=False)

    upload = tmp_path / "upload.csv"
    upload.write_text(UPLOAD, encoding="utf-8")
    import app.routers.export as export_mod

    monkeypatch.setattr(export_mod, "get_storage", lambda: _FakeStorage({"upload.csv": upload}))

    from fastapi import FastAPI

    from app.core.middleware import install_observability
    from app.routers import auth, export

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)
    app.include_router(export.router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    seeded: list[str] = []
    yield make_client, domain, seeded

    async with db_session.SessionLocal() as s:
        await s.execute(sa.delete(Study).where(Study.id.in_(seeded)))
        await s.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await s.commit()
    await engine.dispose()
    redis_mod._client = None


async def _seed_study(owner_id: int, seeded: list[str], file_path: str = "upload.csv") -> str:
    sid = f"prev_{uuid.uuid4().hex[:8]}"
    seeded.append(sid)
    async with db_session.SessionLocal() as s:
        s.add(Study(id=sid, name="preview", status="review", file_path=file_path, owner_id=owner_id))
        await s.flush()
        s.add_all([
            Mapping(study_id=sid, raw_column="sample", matched_field="sample_id",
                    confidence_score=1.0, status="accepted"),
            Mapping(study_id=sid, raw_column="gender", matched_field="sex",
                    confidence_score=0.95, status="accepted"),
            Mapping(study_id=sid, raw_column="age", matched_field="age_years",
                    confidence_score=0.7, status="pending"),
            Mapping(study_id=sid, raw_column="notes", matched_field="comment",
                    confidence_score=0.6, status="accepted"),
            OntologyMapping(study_id=sid, field_name="sex", raw_value="F",
                            ontology_term="Female", status="accepted"),
            OntologyMapping(study_id=sid, field_name="sex", raw_value="M",
                            ontology_term="Male", status="pending"),
        ])
        await s.commit()
    return sid


async def _exported(sid: str) -> bool:
    async with db_session.SessionLocal() as s:
        return await s.scalar(sa.select(Study.exported).where(Study.id == sid))


async def test_preview_matches_the_download_and_does_not_mark_export(env):
    make_client, domain, seeded = env
    async with make_client() as c:
        await register_and_login(c, f"admin@{domain}")  # bootstrap admin
        owner = await register_and_login(c, f"owner@{domain}")
        headers = {"Authorization": f"Bearer {owner['access_token']}"}
        sid = await _seed_study(owner["user"]["id"], seeded)

        r = await c.get(f"/api/v1/export/{sid}/preview", headers=headers)
        assert r.status_code == 200, r.text
        body = r.json()
        assert await _exported(sid) is False  # previewing is not exporting

        assert body["summary"] == {
            "rows": 3,
            "columns_before": 4,
            "columns_after": 7,  # sex is curated: the lab's four columns
            "renamed": 4,
            "matched": 0,
            "merged": 0,
            "kept": 0,
            "dropped": 0,
            "pending": 1,
            "changed_cells": 4,
            "changed_rows": 3,
            "compared_cells": 21,
        }
        gender = next(col for col in body["columns"] if col["source"] == "gender")
        assert gender["target"] == "curated_sex"
        # "M"'s term is still pending, so the curated value leaves it out.
        assert gender["value_changes"] == [
            {"before": "F", "after": "Female", "count": 2, "reason": "ontology"},
            {"before": "M", "after": "NA", "count": 1, "reason": "other"},
        ]
        rows = body["rows"]
        assert rows["columns"] == [
            "sample_id",
            "original_sex_value",
            "curated_sex",
            "curated_sex_ontology_term_id",
            "curated_sex_source",
            "age_years",
            "comment",
        ]
        assert [item["line"] for item in rows["items"]] == [1, 2, 3]  # every row by default
        assert rows["changed_total"] == 3
        assert rows["items"][1]["changes"] == [{"column": 2, "before": "M", "reason": "other"}]
        changed = (
            await c.get(
                f"/api/v1/export/{sid}/preview", params={"changed_only": "true"}, headers=headers
            )
        ).json()["rows"]
        assert [item["line"] for item in changed["items"]] == [1, 2, 3]
        assert changed["items"][0]["changes"] == [
            {"column": 2, "before": "F", "reason": "ontology"},
            {"column": 6, "before": "=cmd", "reason": "escaped"},
        ]

        everything = (
            await c.get(
                f"/api/v1/export/{sid}/preview",
                params={"changed_only": "false", "limit": 10},
                headers=headers,
            )
        ).json()["rows"]

        download = await c.get(f"/api/v1/export/{sid}/harmonized", headers=headers)
        assert download.status_code == 200
        exported = list(csv.reader(io.StringIO(download.text)))
        assert exported[0] == everything["columns"]
        assert exported[1:] == [item["values"] for item in everything["items"]]
        # Original cell text survives: no "51.0", "NA" kept, blank stays blank.
        assert exported[1:] == [
            ["S1", "F", "Female", "NA", "gender", "51", "'=cmd"],
            ["S2", "M", "NA", "NA", "gender", "", "fine"],
            ["S3", "F", "Female", "NA", "gender", "7", "NA"],
        ]
        assert await _exported(sid) is True


async def test_preview_is_owner_scoped(env):
    make_client, domain, seeded = env
    async with make_client() as c:
        await register_and_login(c, f"admin@{domain}")
        owner = await register_and_login(c, f"owner@{domain}")
        intruder = await register_and_login(c, f"other@{domain}")
        sid = await _seed_study(owner["user"]["id"], seeded)

        other = {"Authorization": f"Bearer {intruder['access_token']}"}
        assert (await c.get(f"/api/v1/export/{sid}/preview", headers=other)).status_code == 404
        assert (await c.get(f"/api/v1/export/{sid}/preview")).status_code == 401


async def test_export_explains_a_purged_upload(env):
    make_client, domain, seeded = env
    async with make_client() as c:
        await register_and_login(c, f"admin@{domain}")
        owner = await register_and_login(c, f"owner@{domain}")
        headers = {"Authorization": f"Bearer {owner['access_token']}"}
        sid = await _seed_study(owner["user"]["id"], seeded, file_path="purged.csv")

        r = await c.get(f"/api/v1/export/{sid}/harmonized", headers=headers)
        assert r.status_code == 410
        assert "no longer stored" in r.json()["error"]["message"]
        assert await _exported(sid) is False


async def test_preview_validates_paging_and_column(env):
    make_client, domain, seeded = env
    async with make_client() as c:
        await register_and_login(c, f"admin@{domain}")
        owner = await register_and_login(c, f"owner@{domain}")
        headers = {"Authorization": f"Bearer {owner['access_token']}"}
        sid = await _seed_study(owner["user"]["id"], seeded)
        url = f"/api/v1/export/{sid}/preview"

        assert (await c.get(url, params={"limit": 500}, headers=headers)).status_code == 422
        assert (await c.get(url, params={"offset": -1}, headers=headers)).status_code == 422
        unknown = await c.get(url, params={"column": "gender"}, headers=headers)
        assert unknown.status_code == 422  # filters use export column names

        focused = (
            await c.get(url, params={"column": "comment", "changed_only": "true"}, headers=headers)
        ).json()
        assert focused["rows"]["total"] == 1
        assert focused["rows"]["items"][0]["line"] == 1

        # Repeating ``column`` keeps rows changed in any of them.
        either = (
            await c.get(
                url,
                params=[("column", "curated_sex"), ("column", "comment"), ("changed_only", "true")],
                headers=headers,
            )
        ).json()["rows"]
        assert [item["line"] for item in either["items"]] == [1, 2, 3]
        assert either["changed_total"] == 3
        renamed_only = (
            await c.get(
                url,
                params=[("column", "sample_id"), ("column", "age_years"), ("column", "original_sex_value")],
                headers=headers,
            )
        ).json()["rows"]
        assert renamed_only["total"] == 3 and renamed_only["changed_total"] == 0
        one_unknown = await c.get(
            url, params=[("column", "comment"), ("column", "gender")], headers=headers
        )
        assert one_unknown.status_code == 422

        beyond = (await c.get(url, params={"offset": 10}, headers=headers)).json()
        assert beyond["rows"]["total"] == 3 and beyond["rows"]["items"] == []


async def test_report_keeps_each_events_actor_and_details(env):
    from app.repositories import audit as audit_repo

    make_client, domain, seeded = env
    async with make_client() as c:
        owner = await register_and_login(c, f"admin@{domain}")
        headers = {"Authorization": f"Bearer {owner['access_token']}"}
        sid = await _seed_study(owner["user"]["id"], seeded)
        async with db_session.SessionLocal() as s:
            await audit_repo.add_audit_entry(
                s,
                study_id=sid,
                action="harmonize.completed",
                actor_id=owner["user"]["id"],
                actor_kind="engine",
                details={"engine_version": "0.4.1"},
            )
            await s.commit()

        report = (await c.get(f"/api/v1/export/{sid}/report", headers=headers)).json()

    [event] = [e for e in report["audit_log"] if e["action"] == "harmonize.completed"]
    assert event["actor_id"] == owner["user"]["id"]
    assert event["details"] == {"engine_version": "0.4.1", "actor_kind": "engine"}


async def test_downloads_are_audited_with_the_file_hash(env):
    make_client, domain, seeded = env
    async with make_client() as c:
        owner = await register_and_login(c, f"admin@{domain}")
        headers = {"Authorization": f"Bearer {owner['access_token']}"}
        sid = await _seed_study(owner["user"]["id"], seeded)
        assert (await c.get(f"/api/v1/export/{sid}/preview", headers=headers)).status_code == 200
        downloads = [
            await c.get(f"/api/v1/export/{sid}/harmonized", headers=headers),
            await c.get(
                f"/api/v1/export/{sid}/sssom", params={"human_only": "true"}, headers=headers
            ),
        ]
        assert [r.status_code for r in downloads] == [200, 200]

    async with db_session.SessionLocal() as s:
        rows = list(
            await s.scalars(
                sa.select(AuditEvent)
                .where(AuditEvent.action == "export.downloaded")
                .order_by(AuditEvent.id)
            )
        )
    assert [(row.study_id, row.new_value) for row in rows] == [(sid, "harmonized"), (sid, "sssom")]
    for row, response in zip(rows, downloads):
        assert row.actor_id == owner["user"]["id"]
        assert row.details["bytes"] == len(response.content)
        assert row.details["sha256"] == hashlib.sha256(response.content).hexdigest()
    assert rows[1].details["options"] == {"include_pending": False, "human_only": True}
