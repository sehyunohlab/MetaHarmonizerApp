"""The deploy check reuses its accounts and leaves them disabled between runs.

Skips if Postgres is unreachable.
"""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import verify_password
from app.db.models import ApiToken, JobRun, LearnedDecision, Session, User
from app.repositories import learned_decisions as ld_repo
from app.repositories import users as users_repo

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def maker(database_url, monkeypatch):
    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
    except Exception:
        await engine.dispose()
        pytest.skip("dev Postgres not reachable")
    from scripts import production_audit

    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(production_audit, "SessionLocal", maker)
    yield maker
    await engine.dispose()


async def test_deploy_check_reuses_its_accounts_and_leaves_them_disabled(maker):
    from scripts import production_audit

    account, password = await production_audit.open_audit_account("admin")
    assert (account.role, account.is_active) == ("admin", True)
    assert users_repo.is_deploy_check(account.email)
    assert verify_password(password, account.password_hash)
    async with maker() as s:  # what a run leaves on the account
        s.add(Session(user_id=account.id, refresh_jti=uuid.uuid4().hex))
        s.add(ApiToken(user_id=account.id, token_hash=uuid.uuid4().hex, scope="read"))
        s.add(JobRun(owner_id=account.id, kind="harmonize"))
        await ld_repo.record_personal(
            s, owner_id=account.id, kind="schema", source_key="site",
            decision="accept", target_field="body_site",
        )
        await s.commit()
    await production_audit.close_audit_account(account.id)

    again, _ = await production_audit.open_audit_account("admin")
    curator, _ = await production_audit.open_audit_account("curator")
    for opened in (again, curator):
        await production_audit.close_audit_account(opened.id)

    # The same account under a new address, so nobody could lock it out first.
    assert (again.id, again.email == account.email) == (account.id, False)
    assert (curator.role, curator.id == account.id) == ("curator", False)
    async with maker() as s:
        for parked_id in (account.id, curator.id):
            parked = await s.get(User, parked_id)
            assert (parked.is_active, parked.password_hash) == (False, None)
        for column in (Session.user_id, ApiToken.user_id, LearnedDecision.owner_id, JobRun.owner_id):
            count = sa.select(sa.func.count()).where(column == account.id)
            assert await s.scalar(count) == 0


async def test_a_second_audit_refuses_to_start_while_one_runs(maker):
    from scripts import production_audit

    async with maker() as running:  # holds the lock as a run in progress would
        await running.scalar(
            sa.text("SELECT pg_try_advisory_xact_lock(:namespace, 0)"), {"namespace": 0x4D41}
        )
        with pytest.raises(production_audit.AuditFailure, match="another production audit"):
            await production_audit.run("http://127.0.0.1:9")
    async with maker() as s:  # the shared accounts were left alone
        assert await s.scalar(sa.select(sa.func.count()).select_from(User)) == 0


async def test_cleanup_disables_the_accounts_even_when_a_later_step_fails(maker, monkeypatch):
    from scripts import production_audit

    opened = [await production_audit.open_audit_account(role) for role in ("admin", "curator")]
    monkeypatch.setattr(production_audit, "Study", None)  # breaks the study cleanup step
    with pytest.raises(sa.exc.ArgumentError):
        await production_audit.cleanup([account.id for account, _ in opened], [], ["gone"], set())
    async with maker() as s:
        for account, _ in opened:
            parked = await s.get(User, account.id)
            assert (parked.is_active, parked.password_hash) == (False, None)
