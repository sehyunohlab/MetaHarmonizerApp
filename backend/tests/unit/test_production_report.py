from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "production_report.py"
SPEC = importlib.util.spec_from_file_location("production_report", SCRIPT)
assert SPEC and SPEC.loader
production_report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(production_report)


def healthy_check() -> dict:
    return {
        "filesystem": {"used_percent": 50.0},
        "public_health": {"status": 200},
        "metrics": {"configured": True, "status": 200, "server_errors_delta": 0},
        "services": {name: "healthy" for name in ("api", "worker", "postgres", "redis")},
        "queue_depth": 0,
        "active_users_5m": 0,
        "database": {
            "registered_users": 4,
            "unresolved_failures": 0,
            "failed_jobs_24h": 0,
            "oldest_queued_seconds": 0,
        },
        "backup_timer": {"ActiveState": "active"},
        "backup_service": {"Result": "success", "ExecMainExitTimestamp": "Fri 2026-08-14 01:00:00 UTC"},
        "backup_last_success_age_hours": 1.0,
        "kb_timer": {"ActiveState": "active"},
        "kb_service": {"Result": "success"},
    }


def test_parse_size_and_forecast():
    assert production_report.parse_size("12.21GB") == 12_210_000_000
    assert production_report.parse_size("417.6MB (4%)".split(" ", 1)[0]) == 417_600_000
    assert production_report.forecast_days(60, 70, 2) == 5
    assert production_report.forecast_days(60, 70, 0) is None


def test_assess_applies_measured_thresholds():
    check = healthy_check()
    check["filesystem"]["used_percent"] = 70.0
    check["queue_depth"] = 160
    issues = production_report.assess(check, require_backup=False)
    assert {issue["code"] for issue in issues} == {"disk_warning", "queue_warning"}
    assert all(issue["severity"] == "warning" for issue in issues)


def test_disk_warning_is_debounced_across_checks():
    """A rebuild inflates the filesystem for minutes, then releases it."""
    check = healthy_check()
    check["filesystem"]["used_percent"] = 76.0
    first = production_report.assess(check, require_backup=False, disk_warning_streak=1)
    assert "disk_warning" not in {issue["code"] for issue in first}
    second = production_report.assess(check, require_backup=False, disk_warning_streak=2)
    assert "disk_warning" in {issue["code"] for issue in second}


def test_disk_stop_is_never_debounced():
    check = healthy_check()
    check["filesystem"]["used_percent"] = 86.0
    issues = production_report.assess(check, require_backup=False, disk_warning_streak=1)
    assert "disk_stop" in {issue["code"] for issue in issues}


def test_disk_warning_streak_counts_and_resets():
    over = {"filesystem": {"used_percent": 76.0}}
    under = {"filesystem": {"used_percent": 54.0}}
    assert production_report.disk_warning_streak(over, None) == 1
    assert production_report.disk_warning_streak(over, {"disk_warning_streak": 1}) == 2
    assert production_report.disk_warning_streak(under, {"disk_warning_streak": 5}) == 0


def test_cache_volume_markers_exclude_data_volumes():
    """Reclaiming must never be able to select a volume holding real data."""
    for protected in (
        "metaharmonizer_pg_data",
        "metaharmonizer_uploads",
        "metaharmonizer_schema_versions",
        "metaharmonizer_redis_data",
    ):
        assert not any(m in protected for m in production_report.CACHE_VOLUME_MARKERS)
    for reclaimable in (
        "metaharmonizer_engine_cache",
        "metaharmonizer_hf_cache_46b97de77bd8",
        "metaharmonizer_corpus_data",
    ):
        assert any(m in reclaimable for m in production_report.CACHE_VOLUME_MARKERS)


def test_assess_active_user_window_uses_planning_thresholds():
    check = healthy_check()
    check["active_users_5m"] = 40
    assert production_report.assess(check, require_backup=False)[0]["code"] == "active_users_warning"
    check["active_users_5m"] = 50
    issue = production_report.assess(check, require_backup=False)[0]
    assert issue["code"] == "active_users_planning_limit"
    assert issue["severity"] == "warning"


def test_assess_keeps_unconfigured_backup_visible_without_false_claim():
    check = healthy_check()
    check["backup_timer"]["ActiveState"] = "inactive"
    warning = production_report.assess(check, require_backup=False)
    critical = production_report.assess(check, require_backup=True)
    assert warning[0] == {
        "severity": "warning",
        "code": "backup_inactive",
        "message": "Encrypted off-host backup timer is not active.",
    }
    assert critical[0]["severity"] == "critical"


def test_metrics_require_auth_and_alert_on_new_server_errors():
    check = healthy_check()
    check["metrics"] = {"configured": False, "status": 0, "server_errors_delta": 0}
    assert production_report.assess(check, require_backup=False)[0]["code"] == "metrics_auth_unconfigured"

    check["metrics"] = {"configured": True, "status": 200, "server_errors_delta": 2}
    issue = production_report.assess(check, require_backup=False)[0]
    assert issue["code"] == "server_errors"
    assert issue["severity"] == "critical"


def test_prometheus_server_error_count_and_counter_reset():
    text = '\n'.join([
        'http_requests_total{method="GET",path="/healthz",status="200"} 20',
        'http_requests_total{method="GET",path="/api",status="500"} 2',
        'http_requests_total{method="POST",path="/api",status="503"} 3',
    ])
    assert production_report.count_server_errors(text) == 5
    current = {"metrics": {"server_errors_total": 2}}
    production_report.add_counter_deltas(current, {"metrics": {"server_errors_total": 5}})
    assert current["metrics"]["server_errors_delta"] == 0


def test_alert_retries_after_delivery_becomes_available(tmp_path: Path, monkeypatch):
    issues = [{"severity": "warning", "code": "test", "message": "Test warning."}]
    delivered: list[str] = []
    monkeypatch.setattr(production_report, "send_webhook", lambda message: False)
    production_report.alert_if_needed(issues, tmp_path)

    monkeypatch.setattr(
        production_report,
        "send_webhook",
        lambda message: delivered.append(message) is None or True,
    )
    production_report.alert_if_needed(issues, tmp_path)
    assert len(delivered) == 1

    production_report.alert_if_needed([], tmp_path)
    production_report.alert_if_needed(issues, tmp_path)
    alerts = [m for m in delivered if m.startswith("MetaHarmonizer production alert")]
    recoveries = [m for m in delivered if m.startswith("MetaHarmonizer production recovered")]
    assert len(alerts) == 2
    assert len(recoveries) == 1


def test_recovery_is_announced_only_after_a_delivered_alert(tmp_path: Path, monkeypatch):
    delivered: list[str] = []
    monkeypatch.setattr(
        production_report,
        "send_webhook",
        lambda message: delivered.append(message) is None or True,
    )
    production_report.alert_if_needed([], tmp_path)
    assert delivered == []


def test_stale_backup_and_failed_kb_update_are_reported():
    check = healthy_check()
    check["backup_last_success_age_hours"] = None
    check["kb_service"]["Result"] = "exit-code"
    issues = production_report.assess(check, require_backup=True)
    assert {issue["code"] for issue in issues} == {"backup_stale", "kb_update_failed"}


def test_queue_wait_is_reported_independently_of_depth():
    # A short queue of slow jobs is still a long wait for the curator.
    check = healthy_check()
    check["database"]["oldest_queued_seconds"] = 360
    issues = production_report.assess(check, require_backup=False)
    assert [i["code"] for i in issues] == ["queue_wait_warning"]
    assert "6 minutes" in issues[0]["message"]

    check["database"]["oldest_queued_seconds"] = 1200
    issue = production_report.assess(check, require_backup=False)[0]
    assert issue["code"] == "queue_wait_critical"
    assert issue["severity"] == "critical"


def capacity_check(used_percent: float = 72.0) -> dict:
    check = healthy_check()
    check["filesystem"] = {
        "total_bytes": 45 * 1024**3,
        "used_bytes": int(45 * 1024**3 * used_percent / 100),
        "free_bytes": int(45 * 1024**3 * (100 - used_percent) / 100),
        "used_percent": used_percent,
    }
    check["docker_storage"] = {
        "Images": {"size_bytes": 9 * 1024**3, "reclaimable_bytes": 1024**3},
        "Build Cache": {"size_bytes": 8 * 1024**3, "reclaimable_bytes": 8 * 1024**3},
    }
    return check


def test_capacity_summary_reports_current_sizes():
    summary = production_report.capacity_summary(capacity_check())
    assert "72.0% used" in summary
    assert "of 45.0 GiB" in summary
    assert "Docker 17.0 GiB" in summary
    assert "reclaimable" in summary


def test_alert_message_includes_current_capacity(tmp_path: Path, monkeypatch):
    delivered: list[str] = []
    monkeypatch.setattr(production_report, "send_webhook", lambda message: delivered.append(message) is None or True)
    issues = [{"severity": "warning", "code": "disk_warning", "message": "Filesystem use is 72.0%."}]

    production_report.alert_if_needed(issues, tmp_path, capacity=production_report.capacity_summary(capacity_check()))

    assert "Current capacity:" in delivered[0]
    assert "12.6 GiB free" in delivered[0]


def test_reclaim_runs_only_above_threshold_and_respects_cooldown(tmp_path: Path, monkeypatch):
    calls: list[str] = []

    def fake_reclaim(**_kwargs):
        calls.append("reclaim")
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "freed_bytes": 3 * 1024**3,
            "freed_by_type": {"Build Cache": 3 * 1024**3},
            "docker_storage": {"Images": {"size_bytes": 9 * 1024**3, "reclaimable_bytes": 0}},
        }

    monkeypatch.setattr(production_report, "reclaim_storage", fake_reclaim)
    monkeypatch.setattr(production_report, "filesystem_usage", lambda: capacity_check(61.0)["filesystem"])

    below = capacity_check(65.0)
    assert production_report.maybe_reclaim(below, tmp_path) is None
    assert calls == []

    above = capacity_check(72.0)
    result = production_report.maybe_reclaim(above, tmp_path)
    assert result["freed_bytes"] == 3 * 1024**3
    assert above["filesystem"]["used_percent"] == 61.0
    assert "automatic cleanup freed 3.0 GiB" in production_report.capacity_summary(above)

    assert production_report.maybe_reclaim(capacity_check(72.0), tmp_path) is None
    assert calls == ["reclaim"]


def test_auto_prune_can_be_disabled(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPS_AUTO_PRUNE", "0")
    monkeypatch.setattr(production_report, "reclaim_storage", lambda **_: pytest.fail("must not prune"))
    assert production_report.maybe_reclaim(capacity_check(99.0), tmp_path) is None


def test_reclaim_escalates_when_still_above_threshold(tmp_path: Path, monkeypatch):
    passes: list[bool] = []
    usage = iter([capacity_check(88.0)["filesystem"], capacity_check(62.0)["filesystem"]])

    def fake_reclaim(*, cap_build_cache=False, **_kwargs):
        passes.append(cap_build_cache)
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "capped_build_cache": cap_build_cache,
            "freed_bytes": 5 * 1024**3 if cap_build_cache else 0,
            "freed_by_type": {"Build Cache": 5 * 1024**3 if cap_build_cache else 0},
            "docker_storage": {"Images": {"size_bytes": 9 * 1024**3, "reclaimable_bytes": 0}},
        }

    monkeypatch.setattr(production_report, "reclaim_storage", fake_reclaim)
    monkeypatch.setattr(production_report, "filesystem_usage", lambda: next(usage))

    check = capacity_check(90.0)
    result = production_report.maybe_reclaim(check, tmp_path)

    assert passes == [False, True]
    assert result["freed_bytes"] == 5 * 1024**3
    assert check["filesystem"]["used_percent"] == 62.0


def test_backup_success_marker_age(tmp_path: Path):
    marker = tmp_path / "last-success"
    assert production_report.file_age_hours(marker) is None
    marker.write_text("", encoding="utf-8")
    age = production_report.file_age_hours(marker)
    assert age is not None and age < 0.01


def test_snapshot_retention_keeps_newest_files(tmp_path: Path):
    for name in ("001.json", "002.json", "003.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    production_report.prune_snapshots(tmp_path, keep=2)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["002.json", "003.json"]


# /proc/locks as the production kernel prints it; 08:01:2540 is the deploy lock.
PROC_LOCKS = (
    "1: POSIX  ADVISORY  WRITE 999 08:01:77 0 EOF\n"
    "2: FLOCK  ADVISORY  WRITE 731027 08:01:2540 0 EOF\n"
    "2: -> FLOCK  ADVISORY  WRITE 4242 08:01:2540 0 EOF\n"
)


def fake_proc_locks(tmp_path: Path, monkeypatch, table: str) -> Path:
    proc = tmp_path / "locks"
    proc.write_text(table, encoding="utf-8")
    monkeypatch.setattr(production_report, "lock_file_id", lambda path: "08:01:2540")
    return proc


def test_deployment_lock_owner_reads_proc_locks(tmp_path: Path, monkeypatch):
    proc = fake_proc_locks(tmp_path, monkeypatch, PROC_LOCKS)
    assert production_report.deployment_lock_owner(tmp_path / "deploy.lock", proc) == 731027


def test_a_waiter_or_another_file_is_not_a_deployment(tmp_path: Path, monkeypatch):
    proc = fake_proc_locks(
        tmp_path,
        monkeypatch,
        "1: FLOCK  ADVISORY  WRITE 555 08:01:25400 0 EOF\n"
        "2: -> FLOCK  ADVISORY  WRITE 4242 08:01:2540 0 EOF\n",
    )
    assert production_report.deployment_lock_owner(tmp_path / "deploy.lock", proc) is None


def test_no_lock_file_means_no_deployment(tmp_path: Path):
    assert production_report.deployment_lock_owner(tmp_path / "missing.lock") is None


@pytest.mark.skipif(not production_report.PROC_LOCKS.exists(), reason="needs Linux /proc/locks")
def test_deployment_lock_owner_sees_a_real_flock(tmp_path: Path):
    import fcntl

    lock = tmp_path / "deploy.lock"
    lock.touch()
    assert production_report.deployment_lock_owner(lock) is None
    with lock.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert production_report.deployment_lock_owner(lock) == os.getpid()
    assert production_report.deployment_lock_owner(lock) is None


def test_deployment_minutes_follow_one_deployment_and_clear(tmp_path: Path, monkeypatch):
    owners = iter([111, 111, 222, None])
    monkeypatch.setattr(production_report, "deployment_lock_owner", lambda *_: next(owners))
    start = 1_000_000.0

    assert production_report.deployment_minutes(tmp_path, now=start) == 0
    assert production_report.deployment_minutes(tmp_path, now=start + 600) == 10
    assert production_report.deployment_minutes(tmp_path, now=start + 720) == 0  # the next deployment
    assert production_report.deployment_minutes(tmp_path, now=start + 900) is None
    assert not (tmp_path / "deployment.json").exists()


def test_check_is_skipped_while_a_deployment_holds_the_lock(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPS_DEPLOY_PAUSE_MAX_MINUTES", raising=False)
    monkeypatch.setattr(production_report, "deployment_lock_owner", lambda *_: 731027)
    monkeypatch.setattr(production_report, "collect_check", lambda repo: pytest.fail("must not check"))
    monkeypatch.setattr(production_report, "reclaim_storage", lambda **_: pytest.fail("must not prune"))
    state = tmp_path / "ops"

    assert production_report.main(["check", "--repo", str(tmp_path), "--state-dir", str(state)]) == 0

    assert "check skipped" in json.loads(capsys.readouterr().out)["paused"]
    assert not (state / "alert-state.json").exists()
    assert not (state / "latest-check.json").exists()


def test_a_deployment_past_the_pause_limit_is_checked_and_reported(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPS_DEPLOY_PAUSE_MAX_MINUTES", raising=False)
    state = tmp_path / "ops"
    state.mkdir()
    (state / "deployment.json").write_text(
        json.dumps({"owner": 731027, "since": time.time() - 61 * 60}), encoding="utf-8"
    )
    monkeypatch.setattr(production_report, "deployment_lock_owner", lambda *_: 731027)
    check = capacity_check(50.0)
    check["timestamp"] = "2026-10-08T19:00:00+00:00"
    monkeypatch.setattr(production_report, "collect_check", lambda repo: check)
    sent: list[str] = []
    monkeypatch.setattr(production_report, "send_webhook", lambda message: sent.append(message) or True)

    assert production_report.main(["check", "--repo", str(tmp_path), "--state-dir", str(state)]) == 0

    issues = json.loads(capsys.readouterr().out)["issues"]
    assert [issue["code"] for issue in issues] == ["deployment_overrun"]
    assert "over 60 minutes" in sent[0]


def test_overrun_alert_does_not_change_while_it_lasts():
    first, later = healthy_check(), healthy_check()
    first["deployment_minutes"], later["deployment_minutes"] = 61.0, 75.0
    assert production_report.assess(first, require_backup=False) == production_report.assess(
        later, require_backup=False
    )


def test_reclaim_storage_prunes_stale_containers_dangling_images_and_capped_cache(monkeypatch):
    commands: list[list[str]] = []
    snapshots = iter([
        {
            "Images": {"size_bytes": 10_000, "reclaimable_bytes": 4_000},
            "Build Cache": {"size_bytes": 8_000, "reclaimable_bytes": 8_000},
        },
        {
            "Images": {"size_bytes": 6_000, "reclaimable_bytes": 0},
            "Build Cache": {"size_bytes": 2_000, "reclaimable_bytes": 0},
        },
    ])
    monkeypatch.setattr(production_report, "docker_storage", lambda: next(snapshots))
    monkeypatch.setattr(production_report, "deploy_lock", lambda _path: nullcontext(True))
    monkeypatch.setattr(production_report, "reclaim_orphaned_cache_volumes", lambda: [])
    monkeypatch.setattr(production_report, "run", lambda cmd, **_kw: commands.append(list(cmd)) or "")
    monkeypatch.delenv("OPS_BUILD_CACHE_KEEP_GB", raising=False)
    monkeypatch.delenv("OPS_CONTAINER_PRUNE_MAX_AGE_HOURS", raising=False)

    result = production_report.reclaim_storage(cap_build_cache=True)

    assert ["docker", "container", "prune", "-f", "--filter", "until=24h"] in commands
    assert ["docker", "image", "prune", "-f"] in commands
    assert ["docker", "builder", "prune", "-f", "--keep-storage=2GB"] in commands
    assert result["freed_bytes"] == 10_000


def kb_set(suffix: str = "") -> list[str]:
    return [f"metaharmonizer_{kind}{suffix}" for kind in ("engine_cache", "corpus_data", "hf_cache")]


def stopped_stack(monkeypatch, volumes: list[str]) -> None:
    """Docker lists ``volumes`` and no container references any of them."""
    monkeypatch.setattr(
        production_report, "run", lambda cmd, **_kw: "\n".join(volumes) if cmd[1:3] == ["volume", "ls"] else ""
    )


def test_cleanup_keeps_the_current_and_retained_kb_volume_sets(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    current = kb_set("_cccccccccccc")
    (tmp_path / ".env").write_text(
        "".join(f"{key}={name}\n" for key, name in zip(production_report.KB_KEYS, current)), encoding="utf-8"
    )
    kb_state = tmp_path / "kb-deploy"
    kb_state.mkdir()
    (kb_state / "releases").write_text("cccccccccccc\nbbbbbbbbbbbb\n", encoding="utf-8")
    (kb_state / "previous-volumes").write_text("\n".join(kb_set()) + "\n", encoding="utf-8")
    monkeypatch.setenv("KB_DEPLOY_STATE_DIR", str(kb_state))
    stopped_stack(monkeypatch, [*kb_set(), *kb_set("_aaaaaaaaaaaa"), *kb_set("_bbbbbbbbbbbb"), *current])

    assert production_report.reclaim_orphaned_cache_volumes() == kb_set("_aaaaaaaaaaaa")


def test_cleanup_keeps_the_default_kb_volumes_while_env_names_none(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("JOB_MODE=queue\n", encoding="utf-8")
    monkeypatch.setenv("KB_DEPLOY_STATE_DIR", str(tmp_path / "no-rollout-yet"))
    stopped_stack(monkeypatch, [*kb_set(), *kb_set("_aaaaaaaaaaaa")])

    assert production_report.reclaim_orphaned_cache_volumes() == kb_set("_aaaaaaaaaaaa")


@pytest.mark.skipif(not production_report.PROC_LOCKS.exists(), reason="needs Linux /proc/locks")
def test_reclaim_holds_the_deploy_lock_and_spares_volumes_during_a_deployment(tmp_path: Path, monkeypatch):
    import fcntl

    lock = tmp_path / "deploy.lock"
    monkeypatch.setenv("OPS_DEPLOY_LOCK_FILE", str(lock))
    holders: list[int | None] = []
    monkeypatch.setattr(production_report, "docker_storage", lambda: {})
    monkeypatch.setattr(
        production_report, "run", lambda cmd, **_kw: holders.append(production_report.deployment_lock_owner(lock)) or ""
    )
    monkeypatch.setattr(production_report, "reclaim_orphaned_cache_volumes", lambda: kb_set("_aaaaaaaaaaaa"))

    assert production_report.reclaim_storage()["removed_volumes"] == kb_set("_aaaaaaaaaaaa")
    assert holders and set(holders) == {os.getpid()}

    with lock.open("a") as deployment:
        fcntl.flock(deployment, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert production_report.reclaim_storage()["removed_volumes"] == []


def test_prune_command_skips_during_active_deployment_and_forwards_cap_flag(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    state = tmp_path / "ops"
    seen_lock_paths: list[Path] = []

    def locked_owner(lock_file: Path, _proc_locks: Path = production_report.PROC_LOCKS) -> int | None:
        seen_lock_paths.append(lock_file)
        return 12345

    def unlocked_owner(lock_file: Path, _proc_locks: Path = production_report.PROC_LOCKS) -> int | None:
        seen_lock_paths.append(lock_file)
        return None

    monkeypatch.setattr(production_report, "deployment_lock_owner", locked_owner)
    monkeypatch.setattr(production_report, "reclaim_storage", lambda **_: pytest.fail("must not prune"))
    assert production_report.main(["prune", "--cap-build-cache", "--repo", str(tmp_path), "--state-dir", str(state)]) == 0
    assert "prune skipped" in json.loads(capsys.readouterr().out)["skipped"]

    seen_cap: list[bool] = []
    monkeypatch.setattr(production_report, "deployment_lock_owner", unlocked_owner)
    monkeypatch.setattr(
        production_report,
        "reclaim_storage",
        lambda *, cap_build_cache=False, **_kw: seen_cap.append(cap_build_cache) or {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "capped_build_cache": cap_build_cache,
            "freed_bytes": 1024**3,
            "freed_by_type": {"Build Cache": 1024**3},
            "removed_volumes": [],
            "docker_storage": {"Images": {"size_bytes": 1024**3, "reclaimable_bytes": 0}},
        },
    )
    monkeypatch.setattr(production_report, "filesystem_usage", lambda: capacity_check(30.0)["filesystem"])
    assert production_report.main(["prune", "--cap-build-cache", "--repo", str(tmp_path), "--state-dir", str(state)]) == 0
    assert seen_cap == [True]
    assert len(seen_lock_paths) == 2
    assert (state / "last-prune.json").exists()


def test_registered_users_leaves_out_the_deploy_check_accounts(monkeypatch):
    from app.repositories.users import DEPLOY_CHECK_DOMAIN

    commands: list[str] = []

    def compose(_repo, *args):
        commands.append(args[-1])
        return '{"registered_users": 1}'

    monkeypatch.setattr(production_report, "compose", compose)
    assert production_report.database_metrics(Path(".")) == {"registered_users": 1}
    assert f"'%@{DEPLOY_CHECK_DOMAIN}'" in commands[0]


def test_checks_watch_this_deployments_own_address(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPS_HEALTH_URL", raising=False)
    env_file = tmp_path / ".env"
    with pytest.raises(SystemExit, match="APP_BASE_URL"):
        production_report.deployment_url(tmp_path, "/healthz", "OPS_HEALTH_URL")
    env_file.write_text("APP_BASE_URL=\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="OPS_HEALTH_URL"):
        production_report.deployment_url(tmp_path, "/healthz", "OPS_HEALTH_URL")

    env_file.write_text("APP_BASE_URL=https://harmonize.example.org/   # ours\n", encoding="utf-8")
    url = production_report.deployment_url(tmp_path, "/healthz", "OPS_HEALTH_URL")
    assert url == "https://harmonize.example.org/healthz"
    monkeypatch.setenv("OPS_HEALTH_URL", "http://10.0.0.5/healthz")
    url = production_report.deployment_url(tmp_path, "/healthz", "OPS_HEALTH_URL")
    assert url == "http://10.0.0.5/healthz"


def deployment(tmp_path: Path, *settings: str) -> Path:
    """A checkout whose ``.env`` lists its Compose files and holds ``settings``."""
    lines = ("COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml", *settings)
    (tmp_path / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path


def test_compose_runs_with_the_files_the_operator_listed(tmp_path: Path, monkeypatch):
    calls = []
    monkeypatch.setattr(production_report, "run", lambda command, **kw: calls.append((command, kw["cwd"])))
    with pytest.raises(SystemExit, match="COMPOSE_FILE"):
        production_report.compose(tmp_path, "ps")
    production_report.compose(deployment(tmp_path), "ps")
    assert calls == [(["docker", "compose", "ps"], tmp_path)]


MANAGED = "EXTERNAL_DATABASE_URL=postgresql+asyncpg://db.example.org/metaharmonizer"


def test_a_managed_database_is_queried_with_the_apps_own_connection(
    tmp_path: Path, monkeypatch, database_url
):
    def run_in_the_api(command, **_kwargs):
        assert command[:6] == ["docker", "compose", "exec", "-T", "api", "python"]
        return subprocess.run(
            [sys.executable, *command[6:]],
            cwd=SCRIPT.parents[1] / "backend",
            env={**os.environ, "DATABASE_URL": database_url},
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    monkeypatch.setattr(production_report, "run", run_in_the_api)
    metrics = production_report.database_metrics(deployment(tmp_path, MANAGED))
    assert metrics["database_bytes"] > 0
    assert (metrics["studies"], metrics["unresolved_failures"]) == (0, 0)


def test_an_unreachable_managed_database_is_an_alert_not_a_crash(tmp_path: Path, monkeypatch):
    repo = deployment(tmp_path, MANAGED, "APP_BASE_URL=http://localhost:8080")

    def compose(_repo, *args):
        if "redis" in args:
            return "0"
        if args[0] == "ps":
            return "\n".join(json.dumps({"Service": name, "State": "running"}) for name in ("worker", "redis"))
        raise subprocess.CalledProcessError(1, "docker compose exec api")  # the API is down

    monkeypatch.delenv("OPS_METRICS_BEARER_TOKEN", raising=False)
    monkeypatch.setattr(production_report, "compose", compose)
    monkeypatch.setattr(production_report, "fetch_health", lambda url: (0, ""))
    monkeypatch.setattr(production_report, "docker_storage", dict)
    monkeypatch.setattr(production_report, "filesystem_usage", lambda: capacity_check(50.0)["filesystem"])
    timer = {"ActiveState": "active", "Result": "success"}
    monkeypatch.setattr(production_report, "systemd_state", lambda unit: timer)
    issues = production_report.assess(production_report.collect_check(repo), require_backup=False)
    assert {issue["code"] for issue in issues} == {
        "public_health", "metrics_auth_unconfigured", "service_api", "database_unavailable",
    }
