"""
Application settings — the single source of configuration truth.

Loaded once from environment variables (and an optional ``.env`` for local dev)
via pydantic-settings. Importing ``settings`` anywhere returns the same cached
instance. Boot fails loudly (ValidationError) if a required var is missing or a
value is invalid — there is no silent default for security-critical settings.

Mirrors the catalogue in ``.env.example``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The value shipped in .env.example — rejected at boot so a real deployment can
# never run with a publicly-known signing key.
_PLACEHOLDER_JWT_SECRET = "change-me-in-prod-min-32-bytes-long-string"
# Every other JWT secret published in this repository or its history (the dev
# compose override and run_dashboard.ps1, CI, an earlier .env.public.example).
# Anyone could sign tokens with them, so an internet-facing deployment refuses
# them too.
_PUBLISHED_JWT_SECRETS = frozenset(
    {
        "CHANGE_ME_AT_LEAST_32_BYTES_LONG_RANDOM",
        "dev-secret-key-at-least-32-bytes-long-please",
        "test-secret-key-at-least-32-bytes-long!!",
        "ci-smoke-secret-key-at-least-32-bytes-long!!",
        "ci-external-db-secret-key-at-least-32-bytes!!",
        "ci-production-config-secret-at-least-32-bytes",
    }
)

# A harmonize job fails itself this many seconds before arq's hard timeout
# (JOB_HARD_TIMEOUT_SEC) cancels it, leaving time to record the failure.
JOB_FAILURE_MARGIN_SEC = 60


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # A refused value can be a secret, and these errors end up in deploy logs.
        hide_input_in_errors=True,
    )

    # ── Engine ──────────────────────────────────────────────────────────────
    # The adapter reads ENGINE_IMPL from the environment itself
    # (app/engine_adapter/__init__.py).
    # Confidence at/above which a mapping is auto-accepted; below it the mapping
    # is flagged for review ("pending"). Env-tunable per the spec's auto-accept /
    # flag-for-review bands (configurable via env var + restart).
    auto_accept_threshold: float = 0.9
    # Strict no-egress for Stage-2 schema mapping: every run builds the engine
    # with its NCI EVS matcher off, so it never calls api-evsrest.nci.nih.gov.
    nci_offline_only: bool = False
    gemini_api_key: str | None = None
    umls_api_key: str | None = None

    # ── Datastore / cache ───────────────────────────────────────────────────
    database_url: str = Field(
        default="postgresql+asyncpg://mh:mh_dev_password@localhost:5432/metaharmonizer",
        description="Async SQLAlchemy Postgres DSN.",
    )
    redis_url: str = Field(default="redis://localhost:6379/0")
    # Connection pool per API/worker process. SQLAlchemy's default (5 + 10
    # overflow) serializes ~15 concurrent DB ops/process; size these together
    # with Postgres max_connections for the target concurrency.
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_sec: int = 30

    # ── Job pipeline (Sprint 4) ─────────────────────────────────────────────
    # inline: run harmonize in a thread off the request path (dev — just uvicorn).
    # queue : enqueue to arq workers for horizontal scale (production).
    job_mode: Literal["inline", "queue"] = "inline"
    # Whole-job limit: arq cancels the job task here, and the job fails itself
    # cleanly JOB_FAILURE_MARGIN_SEC earlier. Neither stops the engine thread
    # (Python threads cannot be killed); it finishes in the background.
    job_hard_timeout_sec: int = 900   # 15 min — arq cancels the job
    job_max_attempts: int = 3
    job_retry_delay_sec: int = 30
    # Measured safe real-ML concurrency per worker process. Scale worker
    # containers horizontally when more throughput is needed.
    worker_max_jobs: int = 2
    # Backpressure: refuse new jobs (503 + Retry-After) once this many are
    # pending, so a burst can't grow the queue unbounded / OOM Redis.
    job_max_queue_depth: int = 200
    job_max_active_per_user: int = 3
    # Runs one account may submit in any rolling window (0 = no quota).
    job_quota_per_user: int = 20
    job_quota_window_hours: int = Field(default=24, ge=1)
    max_inline_jobs: int = 8          # inline-mode concurrency cap

    # ── Object storage ──────────────────────────────────────────────────────
    object_store_url: str = "file:///app/data/objects"
    object_store_endpoint: str | None = None   # S3-compatible endpoint (e.g. R2)
    r2_bucket: str | None = None
    r2_key: str | None = None
    r2_secret: str | None = None

    # ── Auth / security ─────────────────────────────────────────────────────
    # Its one effect: outside "demo", the app refuses to start when anyone can
    # get in unapproved, through a "*" email domain or guest access (both below).
    deployment_profile: Literal["production", "demo"] = "production"
    auth_mode: Literal["jwt", "none"] = "jwt"
    jwt_secret: str = Field(
        default=_PLACEHOLDER_JWT_SECRET,
        description="HMAC signing key; must be >= 32 bytes and changed from the default when AUTH_MODE=jwt.",
    )
    access_ttl_min: int = 15
    refresh_ttl_days: int = 30
    # Comma-separated domains whose verified addresses are approved automatically;
    # empty: an administrator approves every account; "*" (demo): any address.
    allowed_email_domains: str = ""
    resend_api_key: str | None = None
    # Email sending (verification + password reset). When resend_api_key is unset
    # In a non-production environment, delivery is skipped when this is unset.
    email_from: str = "MetaHarmonizer <onboarding@resend.dev>"
    app_base_url: str = "http://localhost:5173"
    email_verify_ttl_min: int = 24 * 60  # 24h
    password_reset_ttl_min: int = 30
    # Reset / verification-resend emails one address may receive per hour, sent
    # at most one per 3600/N seconds; refused requests don't extend the wait, so
    # a caller can neither flood nor block an inbox (0 = no cap).
    emails_per_recipient_per_hour: int = 5
    # Set true in production (HTTPS) so the refresh cookie is Secure-only.
    cookie_secure: bool = False
    # Lock an account after this many consecutive failed logins.
    login_max_failures: int = 5
    login_lockout_min: int = 15
    # Reject signups whose password appears in a known breach (HIBP, fail-open).
    hibp_check: bool = True
    # Ephemeral no-login sessions (Bioinformatics Application Notes access):
    # each visitor gets an isolated anonymous principal backed by an httpOnly
    # cookie with strict upload/row/job caps and automatic TTL purge. Off unless
    # a demo deployment turns it on: a guest needs no account at all.
    anonymous_access_enabled: bool = False
    anonymous_session_ttl_hours: int = 24
    anonymous_max_upload_mb: int = 5
    anonymous_max_upload_rows: int = 500
    anonymous_max_active_jobs: int = 1
    anonymous_max_studies: int = 3
    # Global cap on concurrent/queued guest jobs across all anonymous sessions so
    # bursts of unauthenticated traffic can never saturate the worker pool and
    # starve registered curators (0 = disabled).
    anonymous_max_global_active_jobs: int = 10
    # Per-IP hourly cap on minting new anonymous sessions (blunts automated
    # guest-account/storage floods while still letting workshops behind one NAT
    # start sessions cleanly; 0 = disabled).
    anonymous_sessions_per_ip_per_hour: int = 20

    # ── Web / CORS ──────────────────────────────────────────────────────────
    cors_origins: str = "http://localhost:5173,http://localhost:8080"

    # ── Rate limiting (spec §6.4) ───────────────────────────────────────────
    # Sliding-window budgets per identity (user id when authenticated, else IP).
    # The authenticated budget must comfortably cover an interactive dashboard
    # session: page loads fan out to several endpoints and live job progress is
    # polled, so a tight budget would 429 legitimate use. Anonymous traffic
    # (login/register) stays small to blunt credential-stuffing.
    rate_limit_auth: int = 600
    rate_limit_guest: int = 120
    rate_limit_anon: int = 20
    rate_limit_window_sec: int = 60

    # ── Upload safety (spec §6.4) ───────────────────────────────────────────
    # Byte-size guard (prevents a runaway upload filling the disk).
    max_upload_mb: int = 50
    # Most rows one study may have (0 = no limit). Two studies of this size at once
    # took about half of JOB_HARD_TIMEOUT_SEC on 2 CPU cores and 8 GB of memory
    # (docs/row-limit-report-2027-01-01.md).
    max_upload_rows: int = 2000

    # ── Data retention (spec §6.8) ──────────────────────────────────────────
    # A study's upload is deleted only with the study. Files in the local upload
    # folder that no study references (failed deletes, aborted uploads, s3://
    # staging leftovers) are swept after this many days; 0 disables the sweep.
    retention_uploads_days: int = 90
    retention_revoked_sessions_days: int = 90
    # Never-completed ("idle") studies are deleted this many days after upload —
    # DB rows + cascade children + the uploaded source file. 0 disables the sweep.
    retention_idle_study_days: int = 7
    # Append-only audit / activity log retention. Kept ~1 year for forensics;
    # rows are tiny (~a few hundred bytes) so it's cheap. 0 = keep forever.
    retention_audit_days: int = 365
    retention_engine_proposals_days: int = 30

    # ── Observability ───────────────────────────────────────────────────────
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    sentry_dsn: str | None = None

    # ── Federation-lite (G1) ────────────────────────────────────────────────
    # This instance's identity + Ed25519 signing key (32-byte private seed,
    # hex-encoded). When unset, a dev key is derived from the instance id so
    # local round-trips work; production sets a real key and documents rotation.
    federation_instance_id: str = "local-instance"
    federation_private_key: str | None = None  # hex Ed25519 seed (64 hex chars)
    # Trusted peers: comma-separated ``instance_id:hex_public_key`` pairs whose
    # signed exports this instance will accept on import. Repeat an instance_id
    # with a second key to trust both during a key rotation overlap.
    federation_trusted_keys: str = ""
    # Replay defense: reject a signed bundle whose (signed) created_at is older
    # than this many days; 0 disables the age bound. Small future-dating is
    # tolerated to absorb clock skew between instances.
    federation_max_bundle_age_days: int = 30
    federation_clock_skew_min: int = 5

    # ── Validators (fail-fast) ──────────────────────────────────────────────
    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_strength(cls, v: str, info) -> str:
        # Only enforce when JWT auth is actually in use.
        mode = info.data.get("auth_mode", "jwt")
        if mode == "jwt":
            if v == _PLACEHOLDER_JWT_SECRET:
                raise ValueError(
                    "JWT_SECRET is still the shipped default — set a strong random value "
                    "(e.g. `openssl rand -hex 32`)."
                )
            if len(v.encode("utf-8")) < 32:
                raise ValueError("JWT_SECRET must be at least 32 bytes when AUTH_MODE=jwt")
        return v

    @model_validator(mode="after")
    def _auto_secure_cookie(self):
        # An HTTPS deployment must send the refresh cookie as Secure; enable it
        # automatically so a prod instance can't accidentally leak it over the
        # wire because COOKIE_SECURE was forgotten.
        if self.app_base_url.lower().startswith("https://") and not self.cookie_secure:
            object.__setattr__(self, "cookie_secure", True)
        return self

    @model_validator(mode="after")
    def _guard_auth_mode(self):
        # AUTH_MODE=none disables ALL authentication. Fine for a local / self-host
        # install on a trusted network (http://localhost), but never for an
        # internet-facing HTTPS deployment. Fail fast so a prod misconfiguration
        # can't silently ship a wide-open instance.
        if self.auth_mode == "none" and (
            self.cookie_secure or self.app_base_url.lower().startswith("https://")
        ):
            raise ValueError(
                "AUTH_MODE=none is not allowed for an internet-facing deployment "
                "(https APP_BASE_URL / COOKIE_SECURE set). Use AUTH_MODE=jwt in "
                "production; AUTH_MODE=none is only for local/self-host use."
            )
        return self

    @model_validator(mode="after")
    def _open_access_needs_demo_profile(self):
        if self.deployment_profile == "demo":
            return self
        problems = []
        if any("*" in domain for domain in self.allowed_email_domain_list):
            problems.append(
                "ALLOWED_EMAIL_DOMAINS contains a wildcard: list each email domain to approve, "
                "or leave it empty so an administrator approves every account."
            )
        if self.anonymous_access_enabled:
            problems.append(
                "ANONYMOUS_ACCESS_ENABLED lets people in without an account: set it to false."
            )
        if problems:
            raise ValueError(
                " ".join(problems)
                + " Only a public demonstrator (DEPLOYMENT_PROFILE=demo) may be open to anyone."
            )
        return self

    @model_validator(mode="after")
    def _reject_published_jwt_secret(self):
        if self.is_production_like and self.jwt_secret in _PUBLISHED_JWT_SECRETS:
            raise ValueError(
                "JWT_SECRET is a value published in the repository, so anyone could sign "
                "tokens with it. An internet-facing deployment (https APP_BASE_URL / "
                "COOKIE_SECURE set) needs a strong random value "
                "(e.g. `openssl rand -hex 32`)."
            )
        return self

    @model_validator(mode="after")
    def _propagate_gemini_key(self):
        # The engine's LLM client and the adapter read GEMINI_API_KEY from the
        # process env. Mirror a key supplied via .env so LLM detection is
        # consistent everywhere; absent -> every LLM feature stays disabled.
        if self.gemini_api_key and not os.getenv("GEMINI_API_KEY"):
            os.environ["GEMINI_API_KEY"] = self.gemini_api_key
        return self

    @model_validator(mode="after")
    def _hard_timeout_above_failure_margin(self):
        # Jobs fail themselves JOB_FAILURE_MARGIN_SEC before the hard timeout.
        if self.job_hard_timeout_sec <= JOB_FAILURE_MARGIN_SEC:
            raise ValueError(
                f"JOB_HARD_TIMEOUT_SEC must be greater than {JOB_FAILURE_MARGIN_SEC}"
            )
        return self

    @property
    def is_production_like(self) -> bool:
        """Heuristic: internet-facing deployment (HTTPS base URL or Secure cookie)."""
        return self.cookie_secure or self.app_base_url.lower().startswith("https://")

    @property
    def is_local(self) -> bool:
        """Only this machine is meant to reach the instance. Plain http alone doesn't
        say so: everyone on an internal network reaches http://harmonizer.internal."""
        host = urlsplit(self.app_base_url).hostname
        return not self.is_production_like and host in {"localhost", "127.0.0.1", "::1"}

    @property
    def llm_enabled(self) -> bool:
        """LLM (Gemini) features are available only when an API key is configured."""
        return bool(self.gemini_api_key)

    @field_validator("auto_accept_threshold")
    @classmethod
    def _auto_accept_range(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError("AUTO_ACCEPT_THRESHOLD must be between 0.0 and 1.0")
        return v

    # ── Derived helpers ─────────────────────────────────────────────────────
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_email_domain_list(self) -> list[str]:
        return [d.strip().lower().lstrip("@") for d in self.allowed_email_domains.split(",") if d.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return the cached Settings instance (constructed once per process)."""
    return Settings()


settings = get_settings()
