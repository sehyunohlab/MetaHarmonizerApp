#!/usr/bin/env python3
"""Production health checks, capacity snapshots, and growth reports."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


CORE_SERVICES = ("api", "worker", "postgres", "redis")
KB_KEYS = ("ENGINE_CACHE_VOLUME", "CORPUS_DATA_VOLUME", "HF_CACHE_VOLUME")
# What Compose names the KB volumes when .env names none (docker-compose.yml).
KB_DEFAULT_VOLUMES = ("metaharmonizer_engine_cache", "metaharmonizer_corpus_data", "metaharmonizer_hf_cache")


def run(command: list[str], *, timeout: int = 60, cwd: Path | None = None) -> str:
    return subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=cwd,
    ).stdout.strip()


def compose(repo: Path, *args: str, timeout: int = 60) -> str:
    """Run Compose with the files the operator listed in COMPOSE_FILE."""
    if not env_setting(repo, "COMPOSE_FILE"):
        raise SystemExit(
            f"Set COMPOSE_FILE in {repo / '.env'} (see DEPLOY.md): without it Docker "
            "Compose would load the development override."
        )
    return run(["docker", "compose", *args], timeout=timeout, cwd=repo)


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key] = value.split(" #", 1)[0].strip().strip('"').strip("'")
    return values


def env_setting(repo: Path, name: str) -> str:
    """``name`` in the deployment's ``.env``; empty when it isn't set there."""
    env_file = repo / ".env"
    return parse_env(env_file).get(name, "") if env_file.is_file() else ""


def deployment_url(repo: Path, path: str, override: str) -> str:
    """``path`` at this deployment's own address: APP_BASE_URL in its ``.env``,
    unless the ``override`` environment variable holds a full URL."""
    if url := os.getenv(override):
        return url
    base = env_setting(repo, "APP_BASE_URL")
    if not base:
        raise SystemExit(
            f"No address to check: set APP_BASE_URL in {repo / '.env'} to this "
            f"deployment's address, or set {override}."
        )
    return base.rstrip("/") + path


def parse_size(value: str) -> int:
    match = re.fullmatch(r"([0-9.]+)\s*([KMGT]?B)", value.strip(), re.IGNORECASE)
    if not match:
        raise ValueError(f"Unsupported size: {value}")
    units = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}
    return round(float(match.group(1)) * units[match.group(2).upper()])


def human_bytes(value: int | float) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def forecast_days(current: int, threshold: int, daily_growth: float) -> float | None:
    if current >= threshold:
        return 0.0
    if daily_growth <= 0:
        return None
    return (threshold - current) / daily_growth


def filesystem_usage() -> dict[str, Any]:
    disk = shutil.disk_usage("/")
    return {
        "total_bytes": disk.total,
        "used_bytes": disk.used,
        "free_bytes": disk.free,
        "used_percent": round(disk.used / disk.total * 100, 2),
    }


def fetch_health(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=15) as response:  # noqa: S310
            return response.status, response.read(512).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, str(exc)
    except (urllib.error.URLError, TimeoutError) as exc:
        return 0, str(exc)


def fetch_metrics(url: str, token: str) -> tuple[int, str]:
    if not token:
        return 0, ""
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, TimeoutError):
        return 0, ""


def count_server_errors(metrics: str) -> float:
    total = 0.0
    for line in metrics.splitlines():
        if line.startswith("http_requests_total{") and re.search(r'status="5\d\d"', line):
            total += float(line.rsplit(" ", 1)[-1])
    return total


def systemd_state(unit: str) -> dict[str, str]:
    output = run(
        [
            "systemctl", "show", unit,
            "-p", "LoadState", "-p", "UnitFileState", "-p", "ActiveState",
            "-p", "Result", "-p", "LastTriggerUSec", "-p", "ExecMainExitTimestamp",
        ]
    )
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def file_age_hours(path: Path, *, now: datetime | None = None) -> float | None:
    if not path.is_file():
        return None
    current = now or datetime.now(timezone.utc)
    modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return max((current - modified).total_seconds() / 3600, 0.0)


# deploy_revision.sh and deploy_kb_bundle.sh hold an exclusive flock on this
# file for their whole run.
DEPLOY_LOCK_FILE = Path("/tmp/metaharmonizer-deploy.lock")
PROC_LOCKS = Path("/proc/locks")


def lock_file_id(path: Path) -> str | None:
    """``major:minor:inode`` of ``path`` as /proc/locks prints it."""
    if not hasattr(os, "major"):  # not Linux, so there is no /proc/locks either
        return None
    try:
        status = path.stat()
    except OSError:
        return None
    return f"{os.major(status.st_dev):02x}:{os.minor(status.st_dev):02x}:{status.st_ino}"


def deployment_lock_owner(lock_file: Path, proc_locks: Path = PROC_LOCKS) -> int | None:
    """The PID that took the flock on ``lock_file``, or ``None`` if it is free.

    Reading /proc/locks observes the lock without taking it, so a deployment
    starting at that moment is never turned away. The deploy tools take the
    lock with ``flock -n``, which exits at once, so the PID names a finished
    process; it only tells one deployment from the next.
    """
    file_id = lock_file_id(lock_file)
    if file_id is None:
        return None
    try:
        table = proc_locks.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in table.splitlines():
        fields = line.split()
        # "->" marks a process waiting for the lock rather than holding it.
        if "->" in fields or file_id not in fields:
            continue
        try:
            return int(fields[fields.index(file_id) - 1])
        except ValueError:
            return -1  # held, owner not shown
    return None


def deployment_minutes(state_dir: Path, *, now: float | None = None) -> float | None:
    """How long checks have seen the current deployment hold the lock, or ``None``."""
    lock_file = Path(os.getenv("OPS_DEPLOY_LOCK_FILE", str(DEPLOY_LOCK_FILE)))
    state_path = state_dir / "deployment.json"
    owner = deployment_lock_owner(lock_file)
    if owner is None:
        state_path.unlink(missing_ok=True)
        return None
    current = time.time() if now is None else now
    seen = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if seen.get("owner") != owner:
        seen = {"owner": owner, "since": current}
        write_json(state_path, seen)
    return max((current - float(seen["since"])) / 60, 0.0)


def deployment_pause_limit_minutes() -> float:
    return float(os.getenv("OPS_DEPLOY_PAUSE_MAX_MINUTES", "60"))


@contextmanager
def deploy_lock(lock_file: Path) -> Iterator[bool]:
    """Hold the deploy tools' flock for the block; ``False`` if one of them has it."""
    import fcntl  # Linux only, like the deploy tools that share this lock

    with lock_file.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = True
        except BlockingIOError:
            held = False
        yield held


# A managed database has no container to run psql in, so the API's runs the query
# with the application's own connection settings.
API_QUERY = """
import asyncio, sys
from app.db.session import engine
async def main():
    async with engine.connect() as db:
        print((await db.exec_driver_sql(sys.argv[1])).scalar())
asyncio.run(main())
"""


def external_database(repo: Path) -> bool:
    return bool(env_setting(repo, "EXTERNAL_DATABASE_URL"))


def database_metrics(repo: Path) -> dict[str, int]:
    sql = """select json_build_object(
      'database_bytes', pg_database_size(current_database()),
      'registered_users', (select count(*) from users where is_anonymous is false and lower(email) not like '%@deploy-check.example.com'),
      'anonymous_users', (select count(*) from users where is_anonymous is true),
      'studies', (select count(*) from studies),
      'queued_jobs', (select count(*) from job_runs where state='queued'),
      'oldest_queued_seconds', (select coalesce(round(extract(epoch from now() - min(created_at))), 0) from job_runs where state='queued'),
      'running_jobs', (select count(*) from job_runs where state='running'),
      'failed_jobs_24h', (select count(*) from job_runs where state='failed' and created_at >= now() - interval '24 hours'),
      'unresolved_failures', (select count(*) from job_failures where resolved_at is null)
    )::text"""
    if external_database(repo):
        output = compose(repo, "exec", "-T", "api", "python", "-c", API_QUERY, sql)
    else:
        output = compose(
            repo,
            "exec", "-T", "postgres", "sh", "-c",
            f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "{sql}"',
        )
    return {key: int(value) for key, value in json.loads(output).items()}


def service_health(repo: Path) -> dict[str, str]:
    output = compose(repo, "ps", "--format", "json")
    rows = [json.loads(line) for line in output.splitlines() if line.strip()]
    by_service = {row["Service"]: row for row in rows}
    result: dict[str, str] = {}
    for service in CORE_SERVICES:
        if service == "postgres" and external_database(repo):
            continue
        row = by_service.get(service)
        if row is None:
            result[service] = "missing"
        elif row.get("Health"):
            result[service] = row["Health"]
        else:
            result[service] = row.get("State", "unknown")
    return result


def collect_check(repo: Path) -> dict[str, Any]:
    status, body = fetch_health(deployment_url(repo, "/healthz", "OPS_HEALTH_URL"))
    metrics_status, metrics_body = fetch_metrics(
        deployment_url(repo, "/metrics", "OPS_METRICS_URL"),
        os.getenv("OPS_METRICS_BEARER_TOKEN", ""),
    )
    queue_depth = int(compose(repo, "exec", "-T", "redis", "redis-cli", "ZCARD", "arq:queue"))
    active_cutoff = time.time() - 5 * 60
    active_users_5m = int(
        compose(
            repo,
            "exec", "-T", "redis", "redis-cli", "EVAL",
            "redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1]); return redis.call('ZCARD', KEYS[1])",
            "1", "ops:active-users:5m", str(active_cutoff),
        )
    )
    try:
        database = database_metrics(repo)
    except subprocess.SubprocessError:
        database = {}  # reported as its own issue; crashing would silence the others
    backup_success_path = Path(
        os.getenv(
            "OPS_BACKUP_SUCCESS_FILE",
            Path.home() / ".local/state/metaharmonizer/backup/last-success",
        )
    )
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "filesystem": filesystem_usage(),
        "docker_storage": docker_storage(),
        "public_health": {"status": status, "body": body},
        "metrics": {
            "configured": bool(os.getenv("OPS_METRICS_BEARER_TOKEN", "")),
            "status": metrics_status,
            "server_errors_total": count_server_errors(metrics_body),
        },
        "services": service_health(repo),
        "queue_depth": queue_depth,
        "active_users_5m": active_users_5m,
        "database": database,
        "backup_timer": systemd_state("metaharmonizer-backup.timer"),
        "backup_service": systemd_state("metaharmonizer-backup.service"),
        "backup_last_success_age_hours": file_age_hours(backup_success_path),
        "kb_timer": systemd_state("metaharmonizer-kb-update.timer"),
        "kb_service": systemd_state("metaharmonizer-kb-update.service"),
    }


def disk_warning_min_streak() -> int:
    return max(1, int(os.getenv("OPS_DISK_WARNING_MIN_CHECKS", "2")))


def disk_warning_streak(current: dict[str, Any], previous: dict[str, Any] | None) -> int:
    """Consecutive checks at or above the warning threshold, including this one.

    A rebuild inflates the filesystem for a few minutes and then releases it, so
    a single reading over the threshold is not yet worth waking anyone for.
    """
    if float(current["filesystem"]["used_percent"]) < 70:
        return 0
    return int((previous or {}).get("disk_warning_streak", 0)) + 1


def assess(check: dict[str, Any], *, require_backup: bool, disk_warning_streak: int | None = None) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []

    def add(severity: str, code: str, message: str) -> None:
        issues.append({"severity": severity, "code": code, "message": message})

    used = float(check["filesystem"]["used_percent"])
    debounced = disk_warning_streak is not None and disk_warning_streak < disk_warning_min_streak()
    if used >= 85:
        add("critical", "disk_stop", f"Filesystem use is {used:.1f}% (stop threshold 85%).")
    elif used >= 70 and not debounced:
        add("warning", "disk_warning", f"Filesystem use is {used:.1f}% (warning threshold 70%).")
    if check["public_health"]["status"] != 200:
        add("critical", "public_health", f"Public health returned {check['public_health']['status']}.")
    metrics = check.get("metrics", {})
    if not metrics.get("configured"):
        add("warning", "metrics_auth_unconfigured", "5xx alerting requires an admin-scoped metrics bearer token.")
    elif metrics.get("status") != 200:
        add("warning", "metrics_unavailable", f"Metrics returned HTTP {metrics.get('status', 0)}.")
    elif float(metrics.get("server_errors_delta", 0)) > 0:
        add("critical", "server_errors", f"{metrics['server_errors_delta']:.0f} new 5xx responses since the previous check.")
    for service, health in check["services"].items():
        if health not in {"healthy", "running"}:
            add("critical", f"service_{service}", f"{service} is {health}.")
    depth = int(check["queue_depth"])
    if depth >= 200:
        add("critical", "queue_full", f"Queue depth is {depth} (limit 200).")
    elif depth >= 160:
        add("warning", "queue_warning", f"Queue depth is {depth} (80% of limit 200).")
    # Depth alone does not describe what a curator experiences; a short queue of
    # slow jobs still means a long wait.
    oldest_wait = int(check["database"].get("oldest_queued_seconds", 0) or 0)
    if oldest_wait >= 900:
        add(
            "critical",
            "queue_wait_critical",
            f"The oldest queued job has waited {oldest_wait // 60} minutes (limit 15).",
        )
    elif oldest_wait >= 300:
        add(
            "warning",
            "queue_wait_warning",
            f"The oldest queued job has waited {oldest_wait // 60} minutes (expansion trigger 5).",
        )
    active_users = int(check.get("active_users_5m", 0))
    if active_users >= 50:
        add(
            "warning",
            "active_users_planning_limit",
            f"{active_users} distinct authenticated users were active in five minutes (planning limit 50).",
        )
    elif active_users >= 40:
        add(
            "warning",
            "active_users_warning",
            f"{active_users} distinct authenticated users were active in five minutes (expansion trigger 40).",
        )
    database = check["database"]
    if not database:
        add("critical", "database_unavailable", "The database could not be queried.")
    elif database["unresolved_failures"]:
        add("critical", "unresolved_failures", f"{database['unresolved_failures']} job failures are unresolved.")
    elif database["failed_jobs_24h"]:
        add("warning", "recent_failures", f"{database['failed_jobs_24h']} jobs failed in 24 hours.")
    backup_active = check["backup_timer"].get("ActiveState") == "active"
    if not backup_active:
        add(
            "critical" if require_backup else "warning",
            "backup_inactive",
            "Encrypted off-host backup timer is not active.",
        )
    elif require_backup:
        backup_result = check["backup_service"].get("Result")
        if backup_result not in {"success", ""}:
            add("critical", "backup_failed", f"Last backup service result is {backup_result}.")
        backup_age = check.get("backup_last_success_age_hours")
        if backup_age is None or backup_age > 36:
            message = "No completed backup timestamp is available." if backup_age is None else f"Last backup completed {backup_age:.1f} hours ago."
            add("critical", "backup_stale", message)
    if check["kb_timer"].get("ActiveState") != "active":
        add("warning", "kb_timer_inactive", "KB update timer is not active.")
    kb_result = check["kb_service"].get("Result")
    if kb_result not in {"success", ""}:
        add("warning", "kb_update_failed", f"Last KB update service result is {kb_result}.")
    deploying = check.get("deployment_minutes")
    if deploying is not None:
        # The limit, not the running total, keeps the alert fingerprint stable.
        add(
            "warning",
            "deployment_overrun",
            f"A deployment has held the deploy lock for over {deployment_pause_limit_minutes():.0f} "
            "minutes; checks resumed.",
        )
    return issues


def volume_size(volume: str) -> int:
    kib = int(
        run(
            [
                "docker", "run", "--rm", "-v", f"{volume}:/data:ro",
                "alpine:3.20", "sh", "-c", "du -sk /data | cut -f1",
            ],
            timeout=180,
        )
    )
    return kib * 1024


def docker_storage() -> dict[str, dict[str, int]]:
    output = run(["docker", "system", "df", "--format", "{{json .}}"])
    result: dict[str, dict[str, int]] = {}
    for line in output.splitlines():
        row = json.loads(line)
        result[row["Type"]] = {
            "size_bytes": parse_size(row["Size"]),
            "reclaimable_bytes": parse_size(row["Reclaimable"].split(" ", 1)[0]),
        }
    return result


# Regenerable model/corpus caches only. Never data volumes (pg_data, uploads,
# schema_versions), so an unlucky prune while the stack is down cannot lose data.
CACHE_VOLUME_MARKERS = ("engine_cache", "hf_cache", "corpus_data")


def retained_kb_volumes() -> set[str]:
    """The KB volume sets to keep: the current one and those deploy_kb_bundle.sh retains."""
    env = parse_env(Path(".env"))  # main() runs from the repository root
    keep = {env.get(key) or default for key, default in zip(KB_KEYS, KB_DEFAULT_VOLUMES)}
    state = Path(os.getenv("KB_DEPLOY_STATE_DIR", Path.home() / ".local/state/metaharmonizer/kb-deploy"))
    previous = state / "previous-volumes"
    if previous.exists():
        keep.update(previous.read_text(encoding="utf-8").split())
    releases = state / "releases"
    if releases.exists():
        for sha in releases.read_text(encoding="utf-8").split():
            keep.update(f"metaharmonizer_{marker}_{sha}" for marker in CACHE_VOLUME_MARKERS)
    return keep


def reclaim_orphaned_cache_volumes() -> list[str]:
    """Remove regenerable cache volumes no container references any more.

    Compose renames these volumes when the bundle hash changes, leaving the old
    copy behind; nothing else reclaims them. The KB sets the updater keeps stay
    even when unused: the previous release (its rollback) and the current one,
    which nothing references while a deployment has stopped the stack.
    """
    try:
        keep = retained_kb_volumes()
        listed = run(["docker", "volume", "ls", "--format", "{{.Name}}"], timeout=120)
    except Exception:  # noqa: BLE001 — housekeeping must never fail the check
        return []
    removed: list[str] = []
    for name in (n.strip() for n in listed.splitlines()):
        if not name or name in keep or not any(marker in name for marker in CACHE_VOLUME_MARKERS):
            continue
        try:
            if run(["docker", "ps", "-a", "--filter", f"volume={name}", "-q"], timeout=120).strip():
                continue
            run(["docker", "volume", "rm", name], timeout=300)
        except Exception:  # noqa: BLE001 — in use or already gone; skip it
            continue
        removed.append(name)
    return removed


def reclaim_storage(
    *,
    build_cache_max_age_hours: int | None = None,
    cap_build_cache: bool = False,
) -> dict[str, Any]:
    """Free dangling images and build cache.

    Tagged images are deliberately kept so the previously deployed release stays
    available for rollback. ``cap_build_cache`` additionally trims the cache to a
    fixed budget, which is what actually reclaims space when the cache is recent
    but the filesystem is already under pressure. The deploy lock is held
    throughout, so no rollout can stage KB volumes mid-prune; while a deployment
    holds it, volumes are left alone.
    """
    age = build_cache_max_age_hours or int(os.getenv("OPS_BUILD_CACHE_MAX_AGE_HOURS", "168"))
    container_age = int(os.getenv("OPS_CONTAINER_PRUNE_MAX_AGE_HOURS", "24"))
    lock_file = Path(os.getenv("OPS_DEPLOY_LOCK_FILE", str(DEPLOY_LOCK_FILE)))
    with deploy_lock(lock_file) as held:
        before = docker_storage()
        run(["docker", "container", "prune", "-f", "--filter", f"until={container_age}h"], timeout=300)
        run(["docker", "image", "prune", "-f"], timeout=600)
        run(["docker", "builder", "prune", "-f", "--filter", f"until={age}h"], timeout=900)
        if cap_build_cache:
            keep = os.getenv("OPS_BUILD_CACHE_KEEP_GB", "2")
            run(["docker", "builder", "prune", "-f", f"--keep-storage={keep}GB"], timeout=900)
        removed_volumes = reclaim_orphaned_cache_volumes() if held else []
        after = docker_storage()
    freed = {
        kind: max(values["size_bytes"] - after.get(kind, values)["size_bytes"], 0)
        for kind, values in before.items()
    }
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "capped_build_cache": cap_build_cache,
        "freed_bytes": sum(freed.values()),
        "freed_by_type": freed,
        "removed_volumes": removed_volumes,
        "docker_storage": after,
    }


def maybe_reclaim(check: dict[str, Any], state_dir: Path) -> dict[str, Any] | None:
    """Reclaim storage once the filesystem reaches the warning threshold."""
    if os.getenv("OPS_AUTO_PRUNE", "1") != "1":
        return None
    threshold = float(os.getenv("OPS_PRUNE_THRESHOLD_PERCENT", "70"))
    if float(check["filesystem"]["used_percent"]) < threshold:
        return None
    state_path = state_dir / "last-prune.json"
    cooldown = float(os.getenv("OPS_PRUNE_COOLDOWN_HOURS", "6"))
    age = file_age_hours(state_path)
    if age is not None and age < cooldown:
        return None
    result = reclaim_storage()
    usage = filesystem_usage()
    if float(usage["used_percent"]) >= threshold:
        escalated = reclaim_storage(cap_build_cache=True)
        escalated["freed_bytes"] += result["freed_bytes"]
        for kind, value in result["freed_by_type"].items():
            escalated["freed_by_type"][kind] = escalated["freed_by_type"].get(kind, 0) + value
        result = escalated
        usage = filesystem_usage()
    check["filesystem"] = usage
    check["docker_storage"] = result["docker_storage"]
    check["storage_reclaimed"] = result
    write_json(state_path, result)
    return result


def capacity_summary(check: dict[str, Any]) -> str:
    filesystem = check["filesystem"]
    parts = [
        f"Filesystem {filesystem['used_percent']:.1f}% used "
        f"({human_bytes(filesystem['used_bytes'])} of {human_bytes(filesystem['total_bytes'])}, "
        f"{human_bytes(filesystem['free_bytes'])} free)"
    ]
    docker = check.get("docker_storage") or {}
    if docker:
        total = sum(values["size_bytes"] for values in docker.values())
        reclaimable = sum(values["reclaimable_bytes"] for values in docker.values())
        parts.append(f"Docker {human_bytes(total)} ({human_bytes(reclaimable)} reclaimable)")
    reclaimed = (check.get("storage_reclaimed") or {}).get("freed_bytes", 0)
    if reclaimed:
        parts.append(f"automatic cleanup freed {human_bytes(reclaimed)}")
    return "; ".join(parts) + "."


def release_storage(repo: Path, state_dir: Path) -> dict[str, Any]:
    env = parse_env(repo / ".env")
    current_names = [env.get(key, "") for key in KB_KEYS]
    previous_path = state_dir.parent / "kb-deploy" / "previous-volumes"
    previous_names = previous_path.read_text(encoding="utf-8").splitlines() if previous_path.exists() else []
    if not previous_names and any(re.search(r"_[0-9a-f]{12}$", name) for name in current_names):
        available = set(run(["docker", "volume", "ls", "--format", "{{.Name}}"] ).splitlines())
        if all(name in available for name in KB_DEFAULT_VOLUMES):
            previous_names = list(KB_DEFAULT_VOLUMES)

    def measure(names: list[str]) -> dict[str, Any]:
        volumes = {name: volume_size(name) for name in names if name}
        return {"volumes": volumes, "total_bytes": sum(volumes.values())}

    return {
        "current_sha256": env.get("KB_BUNDLE_SHA256", ""),
        "current": measure(current_names),
        "previous": measure(previous_names),
    }


def load_growth(state_dir: Path, current: dict[str, Any]) -> dict[str, Any]:
    snapshots = sorted((state_dir / "snapshots").glob("*.json"))
    if not snapshots:
        return {"sample_days": 0.0, "daily_total_growth_bytes": 0.0, "days_to_70_percent": None, "days_to_85_percent": None}
    oldest = json.loads(snapshots[0].read_text(encoding="utf-8"))
    first_time = datetime.fromisoformat(oldest["timestamp"])
    current_time = datetime.fromisoformat(current["timestamp"])
    days = max((current_time - first_time).total_seconds() / 86400, 0.0)
    if days < 0.5:
        return {"sample_days": round(days, 3), "daily_total_growth_bytes": 0.0, "days_to_70_percent": None, "days_to_85_percent": None}
    filesystem = current["filesystem"]
    daily = (filesystem["used_bytes"] - oldest["filesystem"]["used_bytes"]) / days
    return {
        "sample_days": round(days, 3),
        "daily_total_growth_bytes": round(daily),
        "days_to_70_percent": forecast_days(filesystem["used_bytes"], round(filesystem["total_bytes"] * 0.70), daily),
        "days_to_85_percent": forecast_days(filesystem["used_bytes"], round(filesystem["total_bytes"] * 0.85), daily),
    }


def build_report(repo: Path, state_dir: Path) -> dict[str, Any]:
    check = collect_check(repo)
    check["issues"] = assess(check, require_backup=os.getenv("OPS_REQUIRE_BACKUP", "0") == "1")
    check["kb_releases"] = release_storage(repo, state_dir)
    data_names = [
        "metaharmonizer_uploads", "metaharmonizer_pg_data", "metaharmonizer_redis_data",
        "metaharmonizer_schema_versions", "metaharmonizer_schema_aliases",
    ]
    if external_database(repo):
        data_names.remove("metaharmonizer_pg_data")
    check["data_volumes"] = {name: volume_size(name) for name in data_names}
    check["growth"] = load_growth(state_dir, check)
    return check


def render_report(report: dict[str, Any]) -> str:
    filesystem = report["filesystem"]
    docker = report["docker_storage"]
    releases = report["kb_releases"]
    growth = report["growth"]
    lines = [
        f"# Production operations report - {report['timestamp'][:10]}",
        "",
        "## Status",
        "",
        f"- Public health: HTTP {report['public_health']['status']}",
        f"- Filesystem: {filesystem['used_percent']:.1f}% used; "
        f"{human_bytes(filesystem['used_bytes'])} of {human_bytes(filesystem['total_bytes'])}; "
        f"{human_bytes(filesystem['free_bytes'])} free",
        f"- Queue: {report['queue_depth']} pending; {report['database'].get('unresolved_failures', 'unknown')} unresolved failures",
        f"- Oldest queued job waited: {int(report['database'].get('oldest_queued_seconds', 0) or 0) // 60} minutes",
        f"- Users: {report['active_users_5m']} distinct authenticated users active in five minutes; {report['database'].get('registered_users', 'unknown')} registered",
        f"- Backup timer: {report['backup_timer'].get('ActiveState', 'unknown')}",
        f"- KB update timer: {report['kb_timer'].get('ActiveState', 'unknown')}",
        "",
        "## Storage",
        "",
        "| Component | Size | Reclaimable |",
        "|---|---:|---:|",
    ]
    for name, values in docker.items():
        lines.append(f"| Docker {name.lower()} | {human_bytes(values['size_bytes'])} | {human_bytes(values['reclaimable_bytes'])} |")
    lines.extend([
        f"| Current KB release | {human_bytes(releases['current']['total_bytes'])} | - |",
        f"| Previous KB release | {human_bytes(releases['previous']['total_bytes'])} | removable after retention |",
    ])
    for name, size in report["data_volumes"].items():
        lines.append(f"| {name.removeprefix('metaharmonizer_')} | {human_bytes(size)} | - |")
    reclaimed = (report.get("storage_reclaimed") or {}).get("freed_bytes", 0)
    if reclaimed:
        lines.extend(["", f"Automatic cleanup freed {human_bytes(reclaimed)} during this run."])
    lines.extend(["", "## Growth forecast", ""])
    if growth["sample_days"] < 0.5:
        lines.append("Forecast pending: at least 12 hours of production snapshots are required.")
    elif growth["daily_total_growth_bytes"] <= 0:
        lines.append(f"No positive filesystem growth over {growth['sample_days']:.1f} days.")
    else:
        lines.append(
            f"Observed growth is {human_bytes(growth['daily_total_growth_bytes'])}/day over "
            f"{growth['sample_days']:.1f} days."
        )
        for threshold in (70, 85):
            days = growth[f"days_to_{threshold}_percent"]
            lines.append(f"- Estimated time to {threshold}%: {days:.1f} days" if days is not None else f"- Estimated time to {threshold}%: unavailable")
    lines.extend(["", "## Alerts and ownership", ""])
    if report["issues"]:
        for issue in report["issues"]:
            lines.append(f"- **{issue['severity']} / {issue['code']}**: {issue['message']}")
    else:
        lines.append("- No active threshold violations.")
    lines.extend([
        "- External 3 a.m. delivery remains unverified until an accountable recipient and webhook are configured.",
        "- Backup monitoring becomes critical only after `OPS_REQUIRE_BACKUP=1`; keep it disabled until the R2 restore drill passes.",
        "",
    ])
    return "\n".join(lines)


def send_webhook(message: str) -> bool:
    url = os.getenv("OPS_ALERT_WEBHOOK_URL", "")
    if not url:
        return False
    payload = json.dumps({"text": message}).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
        if response.status >= 300:
            raise RuntimeError(f"alert webhook returned HTTP {response.status}")
    return True


def alert_if_needed(
    issues: list[dict[str, str]],
    state_dir: Path,
    capacity: str | None = None,
) -> None:
    fingerprint = hashlib.sha256(json.dumps(issues, sort_keys=True).encode()).hexdigest()
    state_path = state_dir / "alert-state.json"
    previous = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if not issues:
        if previous.get("fingerprint"):
            if previous.get("delivered"):
                recovery = "MetaHarmonizer production recovered\nAll checks are passing again."
                if capacity:
                    recovery += f"\nCurrent capacity: {capacity}"
                send_webhook(recovery)
            state_path.write_text(
                json.dumps({"fingerprint": "", "delivered": False, "timestamp": datetime.now(timezone.utc).isoformat()}, indent=2) + "\n",
                encoding="utf-8",
            )
        return
    if (
        previous.get("fingerprint") == fingerprint and previous.get("delivered")
    ):
        return
    summary = "MetaHarmonizer production alert\n" + "\n".join(
        f"[{item['severity'].upper()}] {item['message']}" for item in issues
    )
    if capacity:
        summary += f"\nCurrent capacity: {capacity}"
    delivered = send_webhook(summary)
    state_path.write_text(
        json.dumps({"fingerprint": fingerprint, "delivered": delivered, "timestamp": datetime.now(timezone.utc).isoformat()}, indent=2) + "\n",
        encoding="utf-8",
    )


def add_counter_deltas(current: dict[str, Any], previous: dict[str, Any] | None) -> None:
    current_total = float(current.get("metrics", {}).get("server_errors_total", 0))
    previous_total = float((previous or {}).get("metrics", {}).get("server_errors_total", current_total))
    current["metrics"]["server_errors_delta"] = max(current_total - previous_total, 0.0)


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def prune_snapshots(snapshot_dir: Path, keep: int = 400) -> None:
    snapshots = sorted(snapshot_dir.glob("*.json"), reverse=True)
    for snapshot in snapshots[keep:]:
        snapshot.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("check", "report", "prune"))
    parser.add_argument("--repo", type=Path, default=Path(os.getenv("OPS_REPO_ROOT", Path.cwd())))
    parser.add_argument("--state-dir", type=Path, default=Path(os.getenv("OPS_STATE_DIR", Path.home() / ".local/state/metaharmonizer/operations")))
    parser.add_argument(
        "--cap-build-cache",
        action="store_true",
        help="Also trim Docker BuildKit cache down to OPS_BUILD_CACHE_KEEP_GB (default 2 GB) during prune.",
    )
    args = parser.parse_args(argv)
    os.chdir(args.repo)
    args.state_dir.mkdir(parents=True, exist_ok=True)

    if args.command == "prune":
        # Never race an active deploy/build holding the deploy lock.
        lock_file = Path(os.getenv("OPS_DEPLOY_LOCK_FILE", str(DEPLOY_LOCK_FILE)))
        if deployment_lock_owner(lock_file) is not None:
            print(json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "skipped": "A deployment holds the deploy lock; prune skipped.",
            }))
            return 0
        result = reclaim_storage(cap_build_cache=args.cap_build_cache)
        write_json(args.state_dir / "last-prune.json", result)
        print(json.dumps({"freed_bytes": result["freed_bytes"], "capacity": capacity_summary({
            "filesystem": filesystem_usage(),
            "docker_storage": result["docker_storage"],
            "storage_reclaimed": result,
        })}))
        return 0

    if args.command == "check":
        # A deployment restarts services and swaps KB volumes on purpose:
        # checking then raises false alarms, and the cleanup below could remove
        # KB volumes a rollout has staged but not attached yet.
        deploying = deployment_minutes(args.state_dir)
        if deploying is not None and deploying <= deployment_pause_limit_minutes():
            print(json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "paused": f"A deployment holds the deploy lock (seen for {deploying:.0f} min); check skipped.",
            }))
            return 0
        result = collect_check(args.repo)
        result["deployment_minutes"] = deploying
        previous_path = args.state_dir / "latest-check.json"
        previous = json.loads(previous_path.read_text(encoding="utf-8")) if previous_path.exists() else None
        add_counter_deltas(result, previous)
        maybe_reclaim(result, args.state_dir)
        streak = disk_warning_streak(result, previous)
        result["disk_warning_streak"] = streak
        result["issues"] = assess(
            result,
            require_backup=os.getenv("OPS_REQUIRE_BACKUP", "0") == "1",
            disk_warning_streak=streak,
        )
        write_json(previous_path, result)
        alert_if_needed(result["issues"], args.state_dir, capacity=capacity_summary(result))
        print(json.dumps({
            "timestamp": result["timestamp"],
            "capacity": capacity_summary(result),
            "issues": result["issues"],
        }))
        return 2 if any(issue["severity"] == "critical" for issue in result["issues"]) else 0

    result = build_report(args.repo, args.state_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshot = args.state_dir / "snapshots" / f"{stamp}.json"
    write_json(snapshot, result)
    prune_snapshots(snapshot.parent)
    write_json(args.state_dir / "latest-report.json", result)
    markdown = render_report(result)
    (args.state_dir / "latest-report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    if os.getenv("OPS_SEND_DAILY_REPORT", "0") == "1":
        send_webhook(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())