"""User data access (Sprint 3)."""

from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User

# The deploy check's accounts (scripts/production_audit.py) live at this domain.
# They are kept between runs, disabled while idle, and never counted as real
# accounts; registration refuses the domain.
DEPLOY_CHECK_DOMAIN = "deploy-check.example.com"


def is_deploy_check(email: str | None) -> bool:
    return bool(email) and email.lower().endswith(f"@{DEPLOY_CHECK_DOMAIN}")


_IS_REAL_ACCOUNT = ~func.lower(User.email).endswith(f"@{DEPLOY_CHECK_DOMAIN}")


async def get_by_email(db: AsyncSession, email: str) -> User | None:
    stmt = select(User).where(func.lower(User.email) == email.lower())
    return await db.scalar(stmt)


async def get_by_id(db: AsyncSession, user_id: int) -> User | None:
    return await db.get(User, user_id)


async def is_anonymous(db: AsyncSession, user_id: int | None) -> bool:
    """True only for an existing ephemeral guest account. Guests never write to
    shared, permanent stores (audit log, proposal cache, learned decisions)."""
    if user_id is None:
        return False
    user = await db.get(User, user_id)
    return bool(user is not None and user.is_anonymous)


async def count_users(db: AsyncSession, *, include_anonymous: bool = False) -> int:
    """Count accounts, leaving out the deploy check's, which must not stop a
    fresh instance's first sign-up from becoming its admin."""
    stmt = select(func.count()).select_from(User).where(_IS_REAL_ACCOUNT)
    if not include_anonymous:
        stmt = stmt.where(User.is_anonymous.is_(False))
    return await db.scalar(stmt) or 0


async def has_admin(db: AsyncSession) -> bool:
    """True once a real administrator exists: the deploy check's can't run the
    instance, and ``count_users`` leaves it out too."""
    stmt = select(User.id).where(User.role == "admin", _IS_REAL_ACCOUNT).limit(1)
    return await db.scalar(stmt) is not None


async def list_users(db: AsyncSession, *, include_anonymous: bool = False) -> list[User]:
    stmt = select(User).order_by(User.created_at.asc())
    if not include_anonymous:
        stmt = stmt.where(User.is_anonymous.is_(False))
    return list(await db.scalars(stmt))


async def list_admin_emails(db: AsyncSession) -> list[str]:
    """Active admins' emails \u2014 used to notify them of pending approvals."""
    stmt = select(User.email).where(
        User.role == "admin",
        User.is_active.is_(True),
        User.is_anonymous.is_(False),
    )
    return list(await db.scalars(stmt))


async def create_user(
    db: AsyncSession,
    *,
    email: str,
    password_hash: str | None,
    name: str | None,
    role: str,
    approved: bool = False,
    admin_requested: bool = False,
    is_anonymous: bool = False,
) -> User:
    user = User(
        email=email,
        password_hash=password_hash,
        name=name,
        role=role,
        approved=approved,
        admin_requested=admin_requested,
        is_anonymous=is_anonymous,
    )
    db.add(user)
    await db.flush()
    return user


async def set_email_verified(db: AsyncSession, user: User) -> bool:
    """Mark a user's email as confirmed. True only for the call that changed it,
    so concurrent verifications act on the transition once."""
    result = await db.execute(
        update(User)
        .where(User.id == user.id, User.email_verified.is_(False))
        .values(email_verified=True)
    )
    return result.rowcount == 1


async def set_password(db: AsyncSession, user: User, password_hash: str) -> None:
    """Replace a user's password hash (used by the reset flow)."""
    user.password_hash = password_hash
    await db.flush()
