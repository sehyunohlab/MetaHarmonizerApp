from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import EngineProposal
from app.repositories import engine_proposals as proposals


@pytest.mark.asyncio
async def test_engine_proposals_upsert_and_version_scope(database_url):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            await proposals.upsert_many(
                db,
                scope_key="schema:v1:1:0.4.1",
                kind="schema",
                proposals={"gender": {"matched_field": "sex", "confidence_score": 0.9}},
                engine_version="0.4.1",
            )
            await proposals.upsert_many(
                db,
                scope_key="schema:v1:1:0.4.1",
                kind="schema",
                proposals={"gender": {"matched_field": "sex", "confidence_score": 0.95}},
                engine_version="0.4.1",
            )
            await proposals.upsert_many(
                db,
                scope_key="schema:v1:1:0.5.0",
                kind="schema",
                proposals={"gender": {"matched_field": "biological_sex", "confidence_score": 0.8}},
                engine_version="0.5.0",
            )
            await db.commit()

            current = await proposals.lookup(
                db,
                scope_key="schema:v1:1:0.4.1",
                kind="schema",
                keys=["gender"],
            )
            upgraded = await proposals.lookup(
                db,
                scope_key="schema:v1:1:0.5.0",
                kind="schema",
                keys=["gender"],
            )
            await db.commit()

            assert current["gender"]["confidence_score"] == 0.95
            assert upgraded["gender"]["matched_field"] == "biological_sex"
            count = await db.scalar(
                sa.select(sa.func.count()).select_from(EngineProposal).where(
                    EngineProposal.kind == "schema",
                    EngineProposal.source_key == "gender",
                )
            )
            assert count == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_engine_proposals_exceed_one_statement_parameter_limit(database_url):
    # asyncpg allows 32,767 bind parameters per statement: one INSERT fits about
    # 5,400 proposals and one IN list about 32,700 keys.
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    stored = {f"value-{i}": {"term": i} for i in range(6_000)}
    keys = [*stored, *(f"missing-{i}" for i in range(27_000))]
    try:
        async with maker() as db:
            await proposals.upsert_many(
                db,
                scope_key="ontology:large",
                kind="ontology",
                proposals=stored,
                engine_version="0.4.1",
            )
            await db.commit()

            found = await proposals.lookup(
                db, scope_key="ontology:large", kind="ontology", keys=keys
            )
            await db.commit()

            assert found == stored
            used_once = await db.scalar(
                sa.select(sa.func.count()).select_from(EngineProposal).where(
                    EngineProposal.scope_key == "ontology:large",
                    EngineProposal.use_count == 1,
                )
            )
            assert used_once == 6_000
    finally:
        await engine.dispose()
