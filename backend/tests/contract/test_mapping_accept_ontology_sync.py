from __future__ import annotations

import uuid

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.core.settings as settings_mod
import app.db.session as db_session
from app.db.models import AuditEvent, LearnedDecision, Mapping, OntologyMapping, Study, User
from app.repositories import learned_decisions as ld_repo
from app.services.learned_apply import apply_learned_decisions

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

    db_session.engine = engine
    db_session.SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

    import app.core.redis as redis_mod

    redis_mod._client = None
    domain = f"t{uuid.uuid4().hex[:8]}.example.com"
    monkeypatch.setattr(settings_mod.settings, "allowed_email_domains", domain, raising=False)
    monkeypatch.setattr(settings_mod.settings, "hibp_check", False, raising=False)
    monkeypatch.setattr(settings_mod.settings, "auth_mode", "jwt", raising=False)

    from fastapi import FastAPI
    from app.core.middleware import install_observability
    from app.routers import auth, mappings, ontology

    calls: list[dict] = []

    async def fake_rerun(db, **kwargs):
        calls.append(kwargs)
        return {"added": 1, "removed": 0}

    monkeypatch.setattr(mappings, "rerun_column_ontology", fake_rerun)

    app = FastAPI()
    install_observability(app)
    app.include_router(auth.router)
    app.include_router(mappings.router)
    app.include_router(ontology.router)

    def make_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    yield make_client, domain, calls

    async with db_session.SessionLocal() as db:
        await db.execute(sa.delete(Study).where(Study.id.like("accept_sync_%")))
        await db.execute(sa.delete(User).where(User.email.like(f"%@{domain}")))
        await db.commit()
    await engine.dispose()
    redis_mod._client = None


async def _seed(owner_id: int) -> tuple[str, list[int]]:
    study_id = f"accept_sync_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as db:
        db.add(
            Study(
                id=study_id,
                name="accept sync",
                status="review",
                file_path="accept_sync.csv",
                owner_id=owner_id,
            )
        )
        await db.flush()
        rows = [
            Mapping(study_id=study_id, raw_column="site", matched_field="body_site", status="pending"),
            Mapping(study_id=study_id, raw_column="gender", matched_field="sex", status="pending"),
            Mapping(study_id=study_id, raw_column="comment", matched_field="notes", status="pending"),
            Mapping(study_id=study_id, raw_column="unused", matched_field="notes", status="pending"),
        ]
        db.add_all(rows)
        await db.flush()
        ids = [row.id for row in rows]
        await db.commit()
    return study_id, ids


async def test_single_and_batch_accept_sync_approved_fields(env):
    make_client, domain, calls = env
    async with make_client() as client:
        await register_and_login(client, f"admin@{domain}")
        curator = await register_and_login(client, f"curator@{domain}")
        headers = {"Authorization": f"Bearer {curator['access_token']}"}
        _, ids = await _seed(curator["user"]["id"])

        response = await client.post(f"/api/v1/mappings/{ids[0]}/accept", headers=headers)
        assert response.status_code == 200
        assert calls[-1]["raw_column"] == "site"
        assert calls[-1]["old_field"] == calls[-1]["new_field"] == "body_site"

        response = await client.post(
            "/api/v1/mappings/batch",
            headers=headers,
            json={"mapping_ids": ids[1:3], "action": "accepted"},
        )
        assert response.status_code == 200
        assert [(call["raw_column"], call["new_field"]) for call in calls] == [
            ("site", "body_site"),
            ("gender", "sex"),
            ("comment", "notes"),
        ]

        before_reject = len(calls)
        response = await client.post(
            "/api/v1/mappings/batch",
            headers=headers,
            json={"mapping_ids": [ids[3]], "action": "rejected"},
        )
        assert response.status_code == 200
        assert len(calls) == before_reject + 1
        assert calls[-1]["raw_column"] == "unused"
        assert calls[-1]["old_field"] == "notes"
        assert calls[-1]["new_field"] is None

        async with db_session.SessionLocal() as db:
            learned = list(
                await db.scalars(
                    sa.select(LearnedDecision).where(
                        LearnedDecision.owner_id == curator["user"]["id"],
                        LearnedDecision.kind == "schema",
                    )
                )
            )
            decisions = {row.source_key: (row.decision, row.target_field) for row in learned}
            assert decisions == {
                ld_repo.schema_key("site"): ("accept", "body_site"),
                ld_repo.schema_key("gender"): ("accept", "sex"),
                ld_repo.schema_key("comment"): ("accept", "notes"),
                ld_repo.schema_key("unused"): ("reject", None),
            }

            next_study = f"accept_sync_{uuid.uuid4().hex[:8]}"
            db.add(Study(id=next_study, name="next", status="review", owner_id=curator["user"]["id"]))
            await db.flush()
            next_rows = [
                Mapping(study_id=next_study, raw_column="site", matched_field="wrong_site", status="accepted"),
                Mapping(study_id=next_study, raw_column="gender", matched_field="wrong_gender", status="accepted"),
                Mapping(study_id=next_study, raw_column="comment", matched_field="wrong_comment", status="pending"),
                Mapping(study_id=next_study, raw_column="unused", matched_field="wrong_unused", status="pending"),
            ]
            db.add_all(next_rows)
            await db.commit()

            assert await apply_learned_decisions(db, next_study, curator["user"]["id"]) == 4
            await db.commit()
            refreshed = list(
                await db.scalars(sa.select(Mapping).where(Mapping.study_id == next_study))
            )
            applied = {row.raw_column: (row.status, row.curator_field) for row in refreshed}
            assert applied == {
                "site": ("accepted", "body_site"),
                "gender": ("accepted", "sex"),
                "comment": ("accepted", "notes"),
                "unused": ("rejected", None),
            }
            assert applied["site"] != ("accepted", "wrong_site")


async def test_ontology_accept_and_reject_apply_to_next_study(env):
    make_client, domain, _calls = env
    async with make_client() as client:
        await register_and_login(client, f"admin2@{domain}")
        curator = await register_and_login(client, f"ontology@{domain}")
        headers = {"Authorization": f"Bearer {curator['access_token']}"}

        first_study = f"accept_sync_{uuid.uuid4().hex[:8]}"
        async with db_session.SessionLocal() as db:
            db.add(Study(id=first_study, name="ontology source", status="review", owner_id=curator["user"]["id"]))
            await db.flush()
            accepted = OntologyMapping(
                study_id=first_study, field_name="body_site", raw_value="lung",
                ontology_term="Lung", ontology_id="UBERON:0002048", status="pending",
            )
            rejected = OntologyMapping(
                study_id=first_study, field_name="disease", raw_value="noise",
                ontology_term="Neoplasm", ontology_id="NCIT:C3262", status="pending",
            )
            db.add_all([accepted, rejected])
            await db.flush()
            accepted_id, rejected_id = accepted.id, rejected.id
            await db.commit()

        assert (
            await client.post(f"/api/v1/ontology/mappings/{accepted_id}/accept", headers=headers)
        ).status_code == 200
        assert (
            await client.post(f"/api/v1/ontology/mappings/{rejected_id}/reject", headers=headers)
        ).status_code == 200

        async with db_session.SessionLocal() as db:
            next_study = f"accept_sync_{uuid.uuid4().hex[:8]}"
            db.add(Study(id=next_study, name="ontology next", status="review", owner_id=curator["user"]["id"]))
            await db.flush()
            db.add_all(
                [
                    OntologyMapping(
                        study_id=next_study, field_name="body_site", raw_value="lung",
                        ontology_term="Wrong Lung", ontology_id="WRONG:1", status="accepted",
                    ),
                    OntologyMapping(
                        study_id=next_study, field_name="disease", raw_value="noise",
                        ontology_term="Wrong Disease", ontology_id="WRONG:2", status="pending",
                    ),
                ]
            )
            await db.commit()

            assert await apply_learned_decisions(db, next_study, curator["user"]["id"]) == 2
            await db.commit()
            rows = list(
                await db.scalars(
                    sa.select(OntologyMapping)
                    .where(OntologyMapping.study_id == next_study)
                    .order_by(OntologyMapping.field_name)
                )
            )
            by_value = {row.raw_value: row for row in rows}
            assert by_value["lung"].status == "accepted"
            assert by_value["lung"].curator_term == "Lung"
            assert by_value["lung"].curator_id == "UBERON:0002048"
            assert by_value["noise"].status == "rejected"


async def test_accept_and_reject_act_on_the_field_the_review_page_shows(env):
    """A curator's edit survives a single reject and a single accept, as it
    survives a batch decision: every decision acts on the field the review
    page shows (the edit, else the suggestion)."""
    make_client, domain, calls = env
    async with make_client() as client:
        await register_and_login(client, f"admin3@{domain}")
        curator = await register_and_login(client, f"edits@{domain}")
        headers = {"Authorization": "Bearer " + curator["access_token"]}
        _, ids = await _seed(curator["user"]["id"])
        single, mixed = ids[0], ids[1]  # site -> body_site, gender -> sex

        for mid in (single, mixed):
            response = await client.post(
                f"/api/v1/mappings/{mid}/edit",
                headers=headers,
                json={"new_field": "disease", "note": "curated"},
            )
            assert response.status_code == 200

        # Single reject keeps the edit (the batch reject always has).
        response = await client.post(f"/api/v1/mappings/{single}/reject", headers=headers)
        body = response.json()
        assert (body["status"], body["curator_field"], body["curator_note"]) == (
            "rejected", "disease", "curated",
        )
        assert (calls[-1]["raw_column"], calls[-1]["old_field"], calls[-1]["new_field"]) == (
            "site", "disease", None,
        )
        response = await client.post(
            "/api/v1/mappings/batch",
            headers=headers,
            json={"mapping_ids": [mixed], "action": "rejected"},
        )
        assert response.status_code == 200

        # Single accept restores the edited field, whichever way it was rejected.
        for mid, raw in ((single, "site"), (mixed, "gender")):
            response = await client.post(f"/api/v1/mappings/{mid}/accept", headers=headers)
            body = response.json()
            assert (body["status"], body["curator_field"], body["curator_note"]) == (
                "accepted", "disease", "curated",
            )
            assert (calls[-1]["raw_column"], calls[-1]["old_field"], calls[-1]["new_field"]) == (
                raw, "disease", "disease",
            )

        async with db_session.SessionLocal() as db:
            learned = {
                row.source_key: (row.decision, row.target_field)
                for row in await db.scalars(
                    sa.select(LearnedDecision).where(
                        LearnedDecision.owner_id == curator["user"]["id"],
                        LearnedDecision.kind == "schema",
                    )
                )
            }
        assert learned == {
            ld_repo.schema_key("site"): ("accept", "disease"),
            ld_repo.schema_key("gender"): ("accept", "disease"),
        }


async def _audit_rows(study_id: str, action: str) -> list[AuditEvent]:
    async with db_session.SessionLocal() as db:
        return list(
            await db.scalars(
                sa.select(AuditEvent)
                .where(AuditEvent.study_id == study_id, AuditEvent.action == action)
                .order_by(AuditEvent.id)
            )
        )


async def test_schema_decisions_record_what_they_changed(env):
    make_client, domain, _calls = env
    async with make_client() as client:
        await register_and_login(client, f"admin4@{domain}")
        curator = await register_and_login(client, f"audit@{domain}")
        headers = {"Authorization": f"Bearer {curator['access_token']}"}
        first, ids = await _seed(curator["user"]["id"])
        second, other_ids = await _seed(curator["user"]["id"])

        note = "site holds the diagnosis here"
        response = await client.post(
            f"/api/v1/mappings/{ids[0]}/edit",
            headers=headers,
            json={"new_field": "disease", "note": note},
        )
        assert response.status_code == 200
        response = await client.post(f"/api/v1/mappings/{ids[0]}/accept", headers=headers)
        assert response.status_code == 200
        response = await client.post(f"/api/v1/mappings/{ids[2]}/reject", headers=headers)
        assert response.status_code == 200
        # One batch across two studies, with a repeated id.
        response = await client.post(
            "/api/v1/mappings/batch",
            headers=headers,
            json={"mapping_ids": [ids[1], other_ids[2], ids[1]], "action": "rejected"},
        )
        assert response.status_code == 200

    site = {"type": "schema_mapping", "id": ids[0], "label": "site"}
    [edit] = await _audit_rows(first, "edit")
    assert edit.details["target"] == site
    assert edit.details["before"] == {"raw_column": "site", "field": "body_site", "status": "pending"}
    assert edit.details["after"] == {"raw_column": "site", "field": "disease", "status": "accepted"}
    assert (edit.details["reason"], edit.details["actor_kind"]) == (note, "person")
    [accept] = await _audit_rows(first, "accept")
    assert accept.details["target"] == site
    assert accept.details["before"]["status"] == accept.details["after"]["status"] == "accepted"
    assert accept.details["after"]["field"] == "disease"
    [reject] = await _audit_rows(first, "reject")
    assert (reject.old_value, reject.new_value) == ("pending", "rejected")
    assert reject.details["target"] == {"type": "schema_mapping", "id": ids[2], "label": "comment"}
    assert reject.details["after"] == {"raw_column": "comment", "field": "notes", "status": "rejected"}

    for study_id, mapping_id, column, field in (
        (first, ids[1], "gender", "sex"),
        (second, other_ids[2], "comment", "notes"),
    ):
        [batch] = await _audit_rows(study_id, "batch_rejected")
        assert (batch.old_value, batch.new_value) == ("1 mappings", "rejected")
        assert batch.details["mapping_ids"] == [mapping_id]
        assert batch.details["changes"] == [
            {
                "target": {"type": "schema_mapping", "id": mapping_id, "label": column},
                "before": {"raw_column": column, "field": field, "status": "pending"},
                "after": {"raw_column": column, "field": field, "status": "rejected"},
            }
        ]


async def test_ontology_decisions_record_the_previous_status_term_and_curie(env):
    make_client, domain, _calls = env
    async with make_client() as client:
        await register_and_login(client, f"admin5@{domain}")
        curator = await register_and_login(client, f"terms@{domain}")
        headers = {"Authorization": f"Bearer {curator['access_token']}"}
        study_id = f"accept_sync_{uuid.uuid4().hex[:8]}"
        async with db_session.SessionLocal() as db:
            db.add(Study(id=study_id, name="ontology audit", status="review", owner_id=curator["user"]["id"]))
            await db.flush()
            row = OntologyMapping(
                study_id=study_id, field_name="body_site", raw_value="lung",
                ontology_term="Lung", ontology_id="UBERON:0002048", status="rejected",
            )
            db.add(row)
            await db.flush()
            row_id = row.id
            await db.commit()

        url = f"/api/v1/ontology/mappings/{row_id}"
        assert (await client.post(f"{url}/accept", headers=headers)).status_code == 200
        for term, curie, note in (
            ("Respiratory system", "UBERON:0001004", ""),
            ("Lung", "UBERON:0002048", "the engine was right"),
        ):
            response = await client.patch(
                url,
                headers=headers,
                json={"new_term": term, "new_id": curie, "note": note, "remember": False},
            )
            assert response.status_code == 200
        assert (await client.post(f"{url}/reject", headers=headers)).status_code == 200

    lung = {"field": "body_site", "raw_value": "lung", "term": "Lung", "curie": "UBERON:0002048"}
    [accept] = await _audit_rows(study_id, "onto_accept")
    assert accept.old_value == "rejected"
    assert accept.details["target"] == {
        "type": "ontology_mapping", "id": row_id, "label": "body_site: lung",
    }
    assert accept.details["before"] == {**lung, "status": "rejected"}
    assert accept.details["after"] == {**lung, "status": "accepted"}
    first_edit, second_edit = await _audit_rows(study_id, "onto_edit")
    assert "reason" not in first_edit.details
    assert (second_edit.old_value, second_edit.new_value) == ("Respiratory system", "Lung")
    assert second_edit.details["before"] == {
        **lung, "term": "Respiratory system", "curie": "UBERON:0001004", "status": "accepted",
    }
    assert second_edit.details["after"] == {**lung, "status": "accepted"}
    assert second_edit.details["reason"] == "the engine was right"
    [reject] = await _audit_rows(study_id, "onto_reject")
    assert (reject.old_value, reject.new_value) == ("accepted", "rejected")
    assert reject.details["before"] == {**lung, "status": "accepted"}
    assert reject.details["after"] == {**lung, "status": "rejected"}


async def test_rule_applications_are_recorded_as_the_rule(env):
    make_client, domain, _calls = env
    async with make_client() as client:
        curator = await register_and_login(client, f"rules@{domain}")
    owner = curator["user"]["id"]
    study_id = f"accept_sync_{uuid.uuid4().hex[:8]}"
    async with db_session.SessionLocal() as db:
        db.add(Study(id=study_id, name="rules", status="review", owner_id=owner))
        await db.flush()
        mapping = Mapping(study_id=study_id, raw_column="site", matched_field="body_site", status="pending")
        value = OntologyMapping(
            study_id=study_id, field_name="body_site", raw_value="lung",
            ontology_term="Lung tissue", ontology_id="UBERON:0000101", status="pending",
        )
        db.add_all([mapping, value])
        await ld_repo.record_personal(
            db, owner_id=owner, kind="schema", source_key=ld_repo.schema_key("site"),
            decision="accept", target_field="disease",
        )
        await ld_repo.record_personal(
            db, owner_id=owner, kind="ontology",
            source_key=ld_repo.ontology_key("body_site", "lung"),
            decision="accept", target_term="Lung", target_id="UBERON:0002048",
        )
        await db.flush()
        mapping_id, value_id = mapping.id, value.id
        rule_ids = dict(
            (await db.execute(
                sa.select(LearnedDecision.kind, LearnedDecision.id)
                .where(LearnedDecision.owner_id == owner)
            )).all()
        )
        await db.commit()
        assert await apply_learned_decisions(db, study_id, owner, mode="schema") == 2
        await db.commit()

    rows = {row.details["target"]["type"]: row for row in await _audit_rows(study_id, "kb_apply")}
    for kind, row in zip(("schema", "ontology"), (rows["schema_mapping"], rows["ontology_mapping"])):
        assert (row.actor_id, row.details["actor_kind"]) == (owner, "rule")
        assert (row.details["rule_id"], row.details["rule_scope"]) == (rule_ids[kind], "personal")
    row = rows["schema_mapping"]
    assert row.details["target"] == {"type": "schema_mapping", "id": mapping_id, "label": "site"}
    assert row.details["before"] == {"raw_column": "site", "field": "body_site", "status": "pending"}
    assert row.details["after"] == {"raw_column": "site", "field": "disease", "status": "accepted"}
    row = rows["ontology_mapping"]
    lung = {"field": "body_site", "raw_value": "lung"}
    assert row.details["target"] == {"type": "ontology_mapping", "id": value_id, "label": "body_site: lung"}
    assert row.details["before"] == {
        **lung, "term": "Lung tissue", "curie": "UBERON:0000101", "status": "pending",
    }
    assert row.details["after"] == {
        **lung, "term": "Lung", "curie": "UBERON:0002048", "status": "accepted",
    }
