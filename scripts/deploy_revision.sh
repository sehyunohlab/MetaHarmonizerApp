#!/usr/bin/env bash
# Deploy one exact merged application revision on the production host.
#
# The routine path deliberately refuses Alembic changes. Database migrations
# follow the reviewed maintenance-window procedure in docs/release-process.md,
# or run as part of an upgrade between releases (docs/upgrading.md).
set -Eeuo pipefail

usage() {
  cat >&2 <<'EOF'
Usage:
  DEPLOY_BASE_URL=https://example.org ./scripts/deploy_revision.sh <git-ref>
  DEPLOY_BASE_URL=https://example.org ./scripts/deploy_revision.sh --rollback <git-ref> [<from-revision> <to-revision>]
  DEPLOY_BASE_URL=https://example.org ./scripts/deploy_revision.sh --schema <git-ref> <from-revision> <to-revision>
  DEPLOY_BASE_URL=https://example.org ./scripts/deploy_revision.sh --record-current <git-ref>
  DEPLOY_BASE_URL=https://example.org ./scripts/deploy_revision.sh --finalize-schema <git-ref> <alembic-revision>
  DEPLOY_BASE_URL=https://example.org ./scripts/deploy_revision.sh --recover

The first form performs a backup-first deployment of origin/main, or of a
release tag such as v0.3.0 when docs/upgrading.md lists that upgrade; it then
also runs the release's migrations. With DEPLOY_DRY_RUN=1 it changes nothing and
reports what would change and what stands in the way. The rollback form deploys
an older mainline revision. If that revision does not know the live database
revision, it needs both Alembic revisions, and undoes the migrations between
them first. The schema form executes a reviewed migration in a fail-closed
maintenance window. The record form is a one-time bootstrap for the known live
revision. The finalize form validates and records a repaired schema release. The
recover form brings the recorded version back after a deployment that stopped
once its migrations had begun, or was cut off; it undoes the migrations first.

Optional environment:
  DEPLOY_DRY_RUN=1
  DEPLOY_ACCEPT_NO_ROLLBACK=1 (run a migration that cannot be undone)
  DEPLOY_REPO_ROOT=/home/ubuntu/metaHarmonizer
  DEPLOY_STATE_DIR=/var/lib/metaharmonizer/deploy-state
  DEPLOY_LOCK_FILE=/tmp/metaharmonizer-deploy.lock
  DEPLOY_BACKUP_SERVICE=metaharmonizer-backup.service
  DEPLOY_BACKUP_MARKER=$HOME/.local/state/metaharmonizer/backup/last-success
  DEPLOY_KB_TIMER=metaharmonizer-kb-update.timer
  DEPLOY_KB_SERVICE=metaharmonizer-kb-update.service
EOF
  exit 64
}

[[ $# -ge 1 ]] || usage

mode="deploy"
undo_from="" undo_to=""
if [[ "$1" == "--record-current" ]]; then
  [[ $# -eq 2 ]] || usage
  mode="record"
  requested_ref="$2"
elif [[ "$1" == "--rollback" ]]; then
  [[ $# -eq 2 || $# -eq 4 ]] || usage
  mode="rollback"
  requested_ref="$2"
  undo_from="${3:-}"
  undo_to="${4:-}"
elif [[ "$1" == "--schema" ]]; then
  [[ $# -eq 4 ]] || usage
  mode="schema"
  requested_ref="$2"
  expected_schema_from="$3"
  expected_schema_to="$4"
elif [[ "$1" == "--finalize-schema" ]]; then
  [[ $# -eq 3 ]] || usage
  mode="finalize-schema"
  requested_ref="$2"
  expected_schema_revision="$3"
elif [[ "$1" == "--recover" ]]; then
  [[ $# -eq 1 ]] || usage
  mode="recover"
  requested_ref="HEAD"
else
  [[ $# -eq 1 ]] || usage
  requested_ref="$1"
fi

: "${DEPLOY_BASE_URL:?Set DEPLOY_BASE_URL to the public HTTPS origin}"

repo_root="${DEPLOY_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$repo_root"

compose=(docker compose)
state_dir="${DEPLOY_STATE_DIR:-${HOME}/.local/state/metaharmonizer/deploy}"
state_file="${state_dir}/current.env"
stable_tool="${state_dir}/bin/deploy_revision.sh"
stable_kb_tool="${state_dir}/bin/deploy_kb_bundle.sh"
lock_file="${DEPLOY_LOCK_FILE:-/tmp/metaharmonizer-deploy.lock}"
backup_service="${DEPLOY_BACKUP_SERVICE:-metaharmonizer-backup.service}"
backup_marker="${DEPLOY_BACKUP_MARKER:-${HOME}/.local/state/metaharmonizer/backup/last-success}"
kb_timer="${DEPLOY_KB_TIMER:-metaharmonizer-kb-update.timer}"
kb_service="${DEPLOY_KB_SERVICE:-metaharmonizer-kb-update.service}"
dry_run="${DEPLOY_DRY_RUN:-0}"

log() {
  printf '[deploy] %s\n' "$*"
}

fail() {
  printf '[deploy] ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "$dry_run" =~ ^[01]$ ]] ||
  fail "DEPLOY_DRY_RUN must be 0 or 1"

# A dry run lists everything that stands in the way; a deployment stops at the
# first.
problems=0
problem() {
  [[ "$dry_run" == "1" ]] || fail "$1"
  printf '[deploy] PROBLEM: %s\n' "$1" >&2
  problems=$((problems + 1))
}

# Compose reads the list of its files from .env. Without one it would load
# docker-compose.override.yml, the development override.
grep -q '^COMPOSE_FILE=.' .env 2>/dev/null ||
  fail "Set COMPOSE_FILE in ${repo_root}/.env first (DEPLOY.md section 2)"

require_command() {
  command -v "$1" >/dev/null 2>&1 || fail "Required command not found: $1"
}

resolve_commit() {
  git rev-parse --verify "$1^{commit}"
}

read_state_value() {
  local key="$1"
  sed -n "s/^${key}=//p" "$state_file" | tail -n 1
}

write_state() {
  local commit="$1"
  local api_image="$2"
  local web_image="$3"
  local alembic_revision="$4"
  local web_revision="$5"
  local previous_commit="$6"
  local previous_api_image="$7"
  local previous_web_image="$8"
  local previous_alembic_revision="$9"
  local previous_web_revision="${10}"
  local release="${11}"
  local previous_release="${12}"
  local timestamp temp_file

  timestamp="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
  mkdir -p "$state_dir"
  chmod 700 "$state_dir"
  temp_file="$(mktemp "${state_dir}/current.env.XXXXXX")"
  {
    printf 'commit=%s\n' "$commit"
    printf 'api_image=%s\n' "$api_image"
    printf 'web_image=%s\n' "$web_image"
    printf 'alembic_revision=%s\n' "$alembic_revision"
    printf 'web_revision=%s\n' "$web_revision"
    printf 'previous_commit=%s\n' "$previous_commit"
    printf 'previous_api_image=%s\n' "$previous_api_image"
    printf 'previous_web_image=%s\n' "$previous_web_image"
    printf 'previous_alembic_revision=%s\n' "$previous_alembic_revision"
    printf 'previous_web_revision=%s\n' "$previous_web_revision"
    # Empty for a deployment that follows main. deploy_kb_bundle.sh reads it.
    printf 'release=%s\n' "$release"
    printf 'previous_release=%s\n' "$previous_release"
    printf 'deployed_at=%s\n' "$timestamp"
  } >"$temp_file"
  chmod 600 "$temp_file"
  mv -f "$temp_file" "$state_file"
}

install_file_atomically() {
  local source="$1"
  local destination="$2"
  local temp_file

  mkdir -p "$(dirname "$destination")"
  temp_file="$(mktemp "${destination}.XXXXXX")"
  cp "$source" "$temp_file"
  chmod 700 "$temp_file"
  mv -f "$temp_file" "$destination"
}

install_stable_tools() {
  local deploy_source="$1"
  local kb_source kb_tool_ref=origin/main

  mkdir -p "$state_dir"
  chmod 700 "$state_dir"
  if [[ "$mode" == "rollback" ]]; then
    # Keep the newer tools: they know both versions.
    install_file_atomically "$deploy_source" "$stable_tool"
    return
  fi
  if [[ -n "$target_release" && "$mode" != "record" ]]; then
    kb_tool_ref="$target_commit"
  fi
  kb_source="$(mktemp "${state_dir}/kb-tool.XXXXXX")"
  if ! git show "${kb_tool_ref}:scripts/deploy_kb_bundle.sh" >"$kb_source"; then
    rm -f "$kb_source"
    return 1
  fi
  install_file_atomically "$deploy_source" "$stable_tool"
  install_file_atomically "$kb_source" "$stable_kb_tool"
  rm -f "$kb_source"
}

commit_success_state() {
  local tool_source="$1"
  shift

  trap '' INT TERM HUP
  install_stable_tools "$tool_source"
  write_state "$@"
  deployment_succeeded=1
  trap 'on_signal INT 130' INT
  trap 'on_signal TERM 143' TERM
  trap 'on_signal HUP 129' HUP
}

running_service_image() {
  local service="$1"
  local container_id
  container_id="$("${compose[@]}" ps -q "$service")"
  [[ -n "$container_id" ]] || fail "No running container found for service: $service"
  docker inspect --format '{{.Image}}' "$container_id"
}

image_id() {
  docker image inspect --format '{{.Id}}' "$1"
}

image_revision() {
  docker image inspect \
    --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$1"
}

served_web_revision() {
  "${compose[@]}" exec -T caddy sh -c \
    'test -f /srv/.release-revision && cat /srv/.release-revision' \
    2>/dev/null || true
}

web_revision_matches() {
  local expected="$1"
  local actual
  actual="$(served_web_revision)"
  if [[ "$expected" == "legacy" ]]; then
    [[ -z "$actual" ]]
  else
    [[ "$actual" == "$expected" ]]
  fi
}

clear_web_revision_marker() {
  "${compose[@]}" run --rm --no-deps --user 0 web-volume-init \
    sh -c 'rm -f /srv/.release-revision'
}

database_revision() {
  "${compose[@]}" exec -T api alembic current 2>/dev/null |
    awk 'NF {print $1; exit}'
}

# The one value that SQL $1 returns, asked with the API's own connection. The rest
# is how Compose reaches the API's image: exec, or run while nothing runs.
database_value() {
  local sql="$1"
  shift
  "${compose[@]}" "$@" -T api python -c '
import asyncio
import sys

from app.db.session import SessionLocal
from sqlalchemy import text


async def value():
    async with SessionLocal() as db:
        return await db.scalar(text(sys.argv[1]))


print(asyncio.run(value()))' "$sql" | tail -n 1
}

# $1 when it names a release, else nothing.
release_tag() {
  if [[ "$1" =~ ^v[0-9][0-9A-Za-z.-]*$ ]] &&
     git rev-parse --quiet --verify "refs/tags/$1" >/dev/null; then
    printf '%s\n' "$1"
  fi
}

# Whether the table in docs/upgrading.md on main lists the upgrade $1 -> $2.
upgrade_listed() {
  grep -qE "^\| *${1//./\\.} *\| *${2//./\\.} *\|" \
    <<<"$(git show origin/main:docs/upgrading.md 2>/dev/null)"
}

# The newest Alembic revision among a commit's migrations.
schema_head() {
  git grep -h -E '^(down_)?revision[: =]' "$1" -- backend/alembic/versions |
    awk '
      {
        is_parent = /^down_/
        while (match($0, /["\047][0-9a-f]+["\047]/)) {
          id = substr($0, RSTART + 1, RLENGTH - 2)
          if (is_parent) parents[id]; else known[id]
          $0 = substr($0, RSTART + RLENGTH)
        }
      }
      END { for (id in known) if (!(id in parents)) print id }'
}

# What the downgrade() of migration $2 in commit $1 removes, or "cannot: <why>"
# when it refuses to run.
undo_cost() {
  git show "$1:$2" | python3 -c '
import ast, re, sys

functions = {n.name: n for n in ast.parse(sys.stdin.read()).body if isinstance(n, ast.FunctionDef)}
if "downgrade" not in functions:
    print("cannot: it has no downgrade")
    sys.exit()
removed = []
for node in ast.walk(functions["downgrade"]):
    if isinstance(node, ast.Raise):
        why = [a.value for a in getattr(node.exc, "args", []) if isinstance(a, ast.Constant)]
        print("cannot:", *why)
        sys.exit()
    call = getattr(getattr(node, "func", None), "attr", "")
    if call in ("drop_table", "drop_column"):
        names = [a.value for a in node.args if isinstance(a, ast.Constant)]
        removed.append(call.removeprefix("drop_") + " " + ".".join(names))
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        for table in re.findall(r"\bDELETE\s+FROM\s+(\w+)", node.value, re.I):
            removed.append("rows of " + table)
print(", ".join(removed))
'
}

# Whether commit $1 has the migration that made Alembic revision $2.
knows_revision() {
  git grep -q -E "revision(: str)?[[:space:]]*=[[:space:]]*['\"]$2['\"]" \
    "$1" -- backend/alembic/versions
}

# List the migrations that commit $2 has and $1 has not. Those that cannot be
# undone also go into $irreversible.
irreversible=""
list_migrations() {
  local file cost
  while IFS= read -r file; do
    cost="$(undo_cost "$2" "$file")"
    if [[ "$cost" == cannot* ]]; then
      irreversible+=" ${file##*/} (${cost#cannot: })"
      log "  ${file##*/}: cannot be undone"
    else
      log "  ${file##*/}: undoing it removes ${cost:-nothing}"
    fi
  done < <(git diff --name-only --no-renames --diff-filter=A "$1" "$2" -- \
    backend/alembic/versions)
}

# The names, and the active NAME=default lines, of a commit's .env.example.
setting_names() {
  git show "$1:.env.example" | sed -nE 's/^#? *([A-Z][A-Z0-9_]+)=.*/\1/p' | sort -u
}
setting_defaults() {
  git show "$1:.env.example" |
    sed -nE 's/^([A-Z][A-Z0-9_]+)=([^#]*).*/\1=\2/p' | sed 's/[[:space:]]*$//' | sort -u
}

# What the operator has to look at in .env. It prints setting names and the
# public defaults, never a value from .env.
report_settings() {
  local old_names old_defaults line name
  old_names="$(setting_names "$deployed_commit")"
  old_defaults="$(setting_defaults "$deployed_commit")"
  while IFS= read -r name; do
    [[ -z "$name" ]] || log "New setting: ${name}"
  done < <(comm -13 <(printf '%s\n' "$old_names") <(setting_names "$target_commit"))
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    if grep -q "^${name}=" .env; then
      log "Setting no longer used, but set in .env: ${name}"
    fi
  done < <(comm -23 <(printf '%s\n' "$old_names") <(setting_names "$target_commit"))
  while IFS= read -r line; do
    name="${line%%=*}"
    [[ "$name" != KB_BUNDLE_* ]] || continue
    if grep -q "^${name}=" <<<"$old_defaults"; then
      log "Changed default, which .env overrides if it sets it: ${name}, from '$(
        sed -n "s/^${name}=//p" <<<"$old_defaults" | head -n 1
      )' to '${line#*=}'"
    fi
  done < <(comm -13 <(printf '%s\n' "$old_defaults") <(setting_defaults "$target_commit"))
}

# Whether the target would start with this .env: a release can refuse what
# another one allows. Its settings run in the running image, with its own code
# mounted over the old one, so nothing has to be built.
check_env_accepted() {
  local source output reason accepted=1
  source="$(mktemp -d)"
  git archive "$target_commit" backend/app | tar -x -C "$source"
  # The container's user is another one.
  chmod -R a+rX "$source"
  output="$("${compose[@]}" run --rm --no-deps -T -v "${source}/backend/app:/app/app:ro" \
    api python -c 'import app.core.settings' 2>&1)" || accepted=0
  rm -rf "$source"
  [[ "$accepted" == "1" ]] && return
  # Pydantic ends its messages with the refused value, which can be a secret.
  reason="$(awk '
    /ValidationError/ {found = 1}
    found && !/For further information/ {sub(/ \[type=.*/, ""); print}' <<<"$output")"
  problem "${requested_ref} would not start with this .env: ${reason:-$(tail -n 3 <<<"$output")}"
}

# The audit of a release before v0.3.0 needs this key on an https site, whether
# or not federation is used, and going back to that release runs its audit.
check_federation_key() {
  local older="$deployed_commit"
  [[ "$mode" != "rollback" ]] || older="$target_commit"
  if [[ "$DEPLOY_BASE_URL" == https://* ]] &&
     ! grep -q '^FEDERATION_PRIVATE_KEY=.' .env &&
     ! git grep -q FEDERATION_PRIVATE_KEY "$older" -- backend/scripts/production_audit.py; then
    problem "Set FEDERATION_PRIVATE_KEY in .env to the output of: openssl rand -hex 32. The final check of ${older:0:12}, the older of the two versions, fails without it, so there would be no way back to it"
  fi
}

kb_checksum() {
  sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-fA-F]{64}).*/\1/p' | tail -n 1 | tr 'A-F' 'a-f'
}

# The knowledge base changes after the deployment, when deploy_kb_bundle.sh
# runs. Needs about 16 GB while it holds both, on top of 8 GB for the images
# (measured with a 3.6 GB bundle).
needed_gb=8
report_knowledge_base() {
  local installed target kb_ref=origin/main
  [[ -z "$new_release" ]] || kb_ref="$target_commit"
  installed="$(kb_checksum <.env)"
  target="$(git show "${kb_ref}:.env.example" | kb_checksum)"
  if [[ "$installed" == "$target" ]]; then
    log "Knowledge base: stays ${target:0:12}"
    return
  fi
  needed_gb=24
  log "Knowledge base: changes from ${installed:0:12} to ${target:0:12} when ${kb_service} next runs"
  curl --fail --silent --location --output /dev/null \
    "https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-${target:0:12}/kb_offline_bundle.sha256" ||
    problem "Knowledge base ${target:0:12} cannot be downloaded from GitHub"
}

report_backup() {
  local hours
  if [[ ! -f "$backup_marker" ]]; then
    problem "No successful backup is on record (${backup_marker}); start ${backup_service} and check its result"
    return
  fi
  hours=$((($(date +%s) - $(stat -c %Y "$backup_marker")) / 3600))
  if ((hours > 36)); then
    problem "The last successful backup is ${hours} hours old; start ${backup_service} and check its result"
  else
    log "Last successful backup: ${hours} hours ago; the deployment makes another before it changes anything"
  fi
}

report_running_work() {
  local jobs
  jobs="$(database_value \
    "SELECT count(*) FROM job_runs WHERE state IN ('queued', 'running')" exec)"
  if [[ "$jobs" != "0" ]]; then
    log "Harmonizations waiting or running: ${jobs}. They go on after the deployment, but its audit has to wait for them and gives up after 15 minutes"
  fi
}

report_disk() {
  local docker_root free_gb
  docker_root="$(docker info --format '{{.DockerRootDir}}')"
  free_gb=$(($(df -Pk "$docker_root" | awk 'NR == 2 {print $4}') / 1024 / 1024))
  log "Free disk space: ${free_gb} GB; the deployment needs about ${needed_gb} GB"
  ((free_gb >= needed_gb)) || problem "Not enough free disk space in ${docker_root}"
}

verify_public_readiness() {
  local response
  response="$(curl --fail --silent --show-error \
    "${DEPLOY_BASE_URL%/}/readyz")" || return 1
  printf '%s' "$response" | python3 -c \
    'import json, sys; raise SystemExit(json.load(sys.stdin).get("ready") is not True)'
}

wait_healthy() {
  local api_id worker_id api_health worker_health

  for _ in $(seq 1 150); do
    api_id="$("${compose[@]}" ps -q api)"
    worker_id="$("${compose[@]}" ps -q worker)"
    api_health="$(docker inspect --format '{{.State.Health.Status}}' \
      "$api_id" 2>/dev/null || true)"
    worker_health="$(docker inspect --format '{{.State.Health.Status}}' \
      "$worker_id" 2>/dev/null || true)"
    if [[ "$api_health" == "healthy" && "$worker_health" == "healthy" ]]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

wait_public() {
  for _ in $(seq 1 60); do
    if verify_public_readiness >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

wait_for_service_inactive() {
  local service="$1"
  local attempts=60

  while systemctl is-active --quiet "$service"; do
    ((attempts--)) || return 1
    sleep 2
  done
}

restart_kb_timer() {
  if [[ "$kb_timer_was_active" == "1" &&
        "$kb_timer_is_stopped" == "1" ]]; then
    sudo systemctl start "$kb_timer" || return 1
    systemctl is-active --quiet "$kb_timer" || return 1
    kb_timer_is_stopped=0
  fi
}

restore_checkout() {
  if [[ "$checkout_changed" != "1" ]]; then
    return
  fi

  if [[ -n "$original_branch" ]]; then
    git switch --quiet "$original_branch" || return 1
  else
    git switch --quiet --detach "$original_checkout" || return 1
  fi
  checkout_changed=0
}

finalize_checkout() {
  if [[ "$mode" == "rollback" || -n "$target_release" ]]; then
    checkout_changed=0
  else
    git switch --quiet main
    git merge --quiet --ff-only "$target_commit"
    checkout_changed=0
  fi
}

recover_deployment() {
  local recovery_failed=0

  log "Recovering the previously recorded application state"
  if [[ "$kb_timer_was_active" == "1" &&
        "$kb_timer_is_stopped" == "0" ]]; then
    sudo systemctl stop "$kb_timer" || recovery_failed=1
    kb_timer_is_stopped=1
  fi
  restore_checkout || recovery_failed=1

  if [[ "$rollback_tags_ready" == "1" ]]; then
    docker tag metaharmonizer-api:rollback metaharmonizer-api:latest ||
      recovery_failed=1
    docker tag metaharmonizer-web:rollback metaharmonizer-web:latest ||
      recovery_failed=1
  fi

  if [[ "$runtime_may_have_changed" == "1" ]]; then
    local recovered_api_container recovered_api_image
    local recovered_worker_container recovered_worker_image
    clear_web_revision_marker || recovery_failed=1
    "${compose[@]}" run --rm web || recovery_failed=1
    "${compose[@]}" up -d --no-deps --force-recreate api worker caddy ||
      recovery_failed=1
    "${compose[@]}" ps || true
    wait_healthy || recovery_failed=1
    wait_public || recovery_failed=1
    recovered_api_container="$("${compose[@]}" ps -q api)" ||
      recovery_failed=1
    recovered_api_image="$(docker inspect --format '{{.Image}}' \
      "$recovered_api_container" 2>/dev/null)" || recovery_failed=1
    recovered_worker_container="$("${compose[@]}" ps -q worker)" ||
      recovery_failed=1
    recovered_worker_image="$(docker inspect --format '{{.Image}}' \
      "$recovered_worker_container" 2>/dev/null)" || recovery_failed=1
    [[ "$recovered_api_image" == "$deployed_api_image" ]] ||
      recovery_failed=1
    [[ "$recovered_worker_image" == "$deployed_api_image" ]] ||
      recovery_failed=1
    web_revision_matches "$deployed_web_revision" || recovery_failed=1
  fi

  if [[ "$recovery_failed" == "0" ]]; then
    restart_kb_timer || recovery_failed=1
  fi
  return "$recovery_failed"
}

contain_schema_failure() {
  local containment_failed=0

  printf '[deploy] Schema migration may have changed the database; entering fail-closed recovery\n' >&2
  if [[ "$kb_timer_was_active" == "1" ]]; then
    sudo systemctl stop "$kb_timer" || containment_failed=1
    kb_timer_is_stopped=1
  fi
  if ! "${compose[@]}" stop api worker caddy; then
    containment_failed=1
  fi
  restore_checkout || containment_failed=1
  printf '[deploy] Application write services and the KB timer remain stopped.\n' >&2
  printf '[deploy] Do not restart them by hand. To undo the migrations and bring the recorded version back, run this tool with --recover.\n' >&2
  return "$containment_failed"
}

deployment_succeeded=0
checkout_changed=0
rollback_tags_ready=0
runtime_may_have_changed=0
kb_timer_was_active=0
kb_timer_is_stopped=0
schema_migration_started=0
original_checkout=""
original_branch=""
failed_command=""
failed_line=""
signal_name=""

on_error() {
  local code=$?
  failed_command="$BASH_COMMAND"
  failed_line="${BASH_LINENO[0]:-${LINENO}}"
  return "$code"
}

on_signal() {
  signal_name="$1"
  exit "$2"
}

on_exit() {
  local code=$?
  trap - ERR INT TERM HUP EXIT

  if [[ "$deployment_succeeded" != "1" ]]; then
    if [[ -n "$signal_name" ]]; then
      printf '[deploy] Interrupted by %s; starting recovery\n' "$signal_name" >&2
    elif [[ -n "$failed_command" ]]; then
      printf '[deploy] Command failed at line %s: %s\n' \
        "$failed_line" "$failed_command" >&2
    fi
    if [[ "$schema_migration_started" == "1" ]]; then
      if ! contain_schema_failure; then
        printf '[deploy] ERROR: schema failure containment was incomplete; operator action is required\n' >&2
      fi
      code=1
    elif [[ "$checkout_changed" == "1" ||
            "$rollback_tags_ready" == "1" ||
            "$runtime_may_have_changed" == "1" ||
            "$kb_timer_is_stopped" == "1" ]] &&
         ! recover_deployment; then
        printf '[deploy] ERROR: automatic recovery was incomplete; operator action is required\n' >&2
        code=1
    fi
  fi

  exit "$code"
}

trap on_error ERR
trap 'on_signal INT 130' INT
trap 'on_signal TERM 143' TERM
trap 'on_signal HUP 129' HUP
trap on_exit EXIT

for command_name in awk curl docker flock git grep install mktemp python3 sed seq sort sudo systemctl; do
  require_command "$command_name"
done
docker compose version >/dev/null

exec 9>"$lock_file"
flock -n 9 || fail "Another application or knowledge-base deployment holds ${lock_file}"

git fetch --prune origin
target_commit="$(resolve_commit "$requested_ref")"
target_release="$(release_tag "$requested_ref")"
origin_main="$(resolve_commit origin/main)"
git merge-base --is-ancestor "$target_commit" origin/main ||
  fail "Target ${target_commit} is not reachable from origin/main"

original_checkout="$(git rev-parse HEAD)"
original_branch="$(git symbolic-ref --quiet --short HEAD || true)"

if [[ "$mode" =~ ^(deploy|schema|finalize-schema)$ &&
      "$target_commit" != "$origin_main" && -z "$target_release" ]]; then
  fail "Forward deployment target must equal the current origin/main, or be a release tag such as v0.3.0"
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
  fail "Tracked worktree changes are present; production builds require a clean checkout"
fi

untracked_release_inputs="$(
  {
    git ls-files --others --exclude-standard -- backend frontend metadata_samples
    git ls-files --others --ignored --exclude-standard -- backend frontend metadata_samples
    git ls-files --others --exclude-standard -- 'docker-compose*.yml' 'Caddyfile*'
    git ls-files --others --ignored --exclude-standard -- 'docker-compose*.yml' 'Caddyfile*'
  } | sort -u
)"
if [[ -n "$untracked_release_inputs" ]]; then
  printf '%s\n' "$untracked_release_inputs" >&2
  fail "Untracked or ignored files could enter a release build context"
fi

if [[ "$mode" == "recover" ]]; then
  # The image may not know the revision, which would stop Alembic.
  current_db_revision="$(
    database_value "SELECT version_num FROM alembic_version" run --rm --no-deps
  )"
else
  current_api_image="$(running_service_image api)"
  current_worker_image="$(running_service_image worker)"
  current_web_image="$(image_id metaharmonizer-web:latest)"
  current_db_revision="$(database_revision)"
fi
[[ "$current_db_revision" =~ ^[0-9a-f]+$ ]] ||
  fail "Could not read the current Alembic revision"

if [[ "$mode" == "record" ]]; then
  [[ "$original_checkout" == "$target_commit" ]] ||
    fail "State bootstrap requires the checkout to match the known live revision"
  [[ ! -e "$state_file" ]] ||
    fail "Deployment state already exists at ${state_file}; refusing to overwrite it"
  [[ "$current_worker_image" == "$current_api_image" ]] ||
    fail "API and worker do not use the same image"

  marker_revision="$(served_web_revision)"
  if [[ "$marker_revision" == "unknown" ]]; then
    # What a first installation builds, because nothing names a commit there.
    log "The images do not say which commit they were built from; recording the checkout's"
  elif [[ -n "$marker_revision" && "$marker_revision" != "$target_commit" ]]; then
    fail "Served web revision ${marker_revision} does not match ${target_commit}"
  fi
  recorded_web_revision="${marker_revision:-legacy}"

  verify_public_readiness
  commit_success_state "${BASH_SOURCE[0]}" \
    "$target_commit" "$current_api_image" "$current_web_image" \
    "$current_db_revision" "$recorded_web_revision" \
    "" "" "" "" "" "$target_release" ""
  log "Recorded current deployment state at ${state_file}"
  log "Commit: ${target_commit}${target_release:+ (${target_release})}"
  log "API image: ${current_api_image}"
  log "Web image: ${current_web_image}"
  exit 0
fi

[[ -f "$state_file" ]] ||
  fail "No deployment state exists; run --record-current for the known live revision first"

kb_service_exec="$(systemctl show "$kb_service" -p ExecStart --value)"
[[ "$kb_service_exec" == *"$stable_kb_tool"* ]] ||
  fail "${kb_service} must execute the stable KB deployment tool at ${stable_kb_tool}"
[[ -x "$stable_kb_tool" ]] ||
  fail "Stable KB deployment tool is missing or not executable: ${stable_kb_tool}"

deployed_commit="$(read_state_value commit)"
deployed_api_image="$(read_state_value api_image)"
deployed_web_image="$(read_state_value web_image)"
deployed_db_revision="$(read_state_value alembic_revision)"
deployed_web_revision="$(read_state_value web_revision)"
previous_commit="$(read_state_value previous_commit)"
previous_api_image="$(read_state_value previous_api_image)"
previous_web_image="$(read_state_value previous_web_image)"
previous_db_revision="$(read_state_value previous_alembic_revision)"
previous_web_revision="$(read_state_value previous_web_revision)"
deployed_release="$(read_state_value release)"
previous_release="$(read_state_value previous_release)"

[[ "$deployed_commit" =~ ^[0-9a-f]{40}$ ]] ||
  fail "Invalid commit in ${state_file}"
git cat-file -e "${deployed_commit}^{commit}" ||
  fail "Recorded commit is not available in the production checkout"
[[ "$deployed_api_image" == sha256:* ]] ||
  fail "Invalid API image ID in ${state_file}"
[[ "$deployed_web_image" == sha256:* ]] ||
  fail "Invalid web image ID in ${state_file}"
[[ "$deployed_web_revision" =~ ^(legacy|unknown|[0-9a-f]{40})$ ]] ||
  fail "Invalid web revision in ${state_file}"
[[ "$deployed_db_revision" =~ ^[0-9a-f]+$ ]] ||
  fail "Invalid Alembic revision in ${state_file}"
docker image inspect "$deployed_api_image" >/dev/null
docker image inspect "$deployed_web_image" >/dev/null

if [[ -n "$previous_commit" ]]; then
  [[ "$previous_commit" =~ ^[0-9a-f]{40}$ ]] ||
    fail "Invalid previous commit in ${state_file}"
  [[ "$previous_api_image" == sha256:* ]] ||
    fail "Invalid previous API image ID in ${state_file}"
  [[ "$previous_web_image" == sha256:* ]] ||
    fail "Invalid previous web image ID in ${state_file}"
  [[ "$previous_db_revision" =~ ^[0-9a-f]+$ ]] ||
    fail "Invalid previous Alembic revision in ${state_file}"
  [[ "$previous_web_revision" =~ ^(legacy|unknown|[0-9a-f]{40})$ ]] ||
    fail "Invalid previous web revision in ${state_file}"
elif [[ -n "$previous_api_image$previous_web_image$previous_db_revision$previous_web_revision" ]]; then
  fail "Incomplete previous deployment state in ${state_file}"
fi

if [[ "$mode" == "finalize-schema" ]]; then
  [[ "$original_checkout" == "$target_commit" ]] ||
    fail "Schema finalization requires the checkout to match the target revision"
  [[ "$expected_schema_revision" =~ ^[0-9a-f]+$ ]] ||
    fail "Expected Alembic revision has an invalid format"
  git merge-base --is-ancestor "$deployed_commit" "$target_commit" ||
    fail "Schema finalization cannot move behind the recorded live revision"
  [[ "$current_db_revision" == "$expected_schema_revision" ]] ||
    fail "Live database revision does not match the reviewed schema target"
  [[ "$(image_revision "$current_api_image")" == "$target_commit" ]] ||
    fail "Running API image is not labeled with the schema-release revision"
  [[ "$current_worker_image" == "$current_api_image" ]] ||
    fail "Running worker does not use the schema-release API image"
  [[ "$(image_revision "$current_web_image")" == "$target_commit" ]] ||
    fail "Current web image is not labeled with the schema-release revision"
  [[ "$(served_web_revision)" == "$target_commit" ]] ||
    fail "Caddy is not serving the schema-release revision"
  verify_public_readiness ||
    fail "Schema release is not publicly ready"
  log "Running mandatory production audit before recording schema release"
  "${compose[@]}" exec -T api \
    python -m scripts.production_audit --origin "${DEPLOY_BASE_URL%/}"
  commit_success_state "$repo_root/scripts/deploy_revision.sh" \
    "$target_commit" "$current_api_image" "$current_web_image" \
    "$current_db_revision" "$target_commit" \
    "$deployed_commit" "$deployed_api_image" "$deployed_web_image" \
    "$deployed_db_revision" "$deployed_web_revision" \
    "$target_release" "$deployed_release"
  log "Schema release state recorded for ${target_commit}"
  exit 0
fi

if [[ "$mode" == "recover" ]]; then
  running_api="$("${compose[@]}" ps -q api)"
  if [[ -n "$running_api" ]] &&
     [[ "$(docker inspect --format '{{.Image}}' "$running_api")" == "$deployed_api_image" ]] &&
     verify_public_readiness 2>/dev/null; then
    fail "The recorded version is up, so there is nothing to recover"
  fi
  log "Bringing back the recorded version ${deployed_commit}${deployed_release:+ (${deployed_release})}"
  log "Database revision: ${current_db_revision}, recorded: ${deployed_db_revision}"
  migrated=0
  if ! knows_revision "$deployed_commit" "$current_db_revision"; then
    migrated=1
    log "Migrations to undo with the image that ran them:"
    list_migrations "$deployed_commit" "$(image_revision metaharmonizer-api:latest)"
    [[ -z "$irreversible" ]] ||
      fail "These migrations cannot be undone:${irreversible}. Restore the backup taken before the upgrade (docs/upgrading.md), or repair the new version and record it (docs/release-process.md section 5)"
  fi
  if [[ "$dry_run" == "1" ]]; then
    deployment_succeeded=1
    log "Dry run passed; nothing was changed"
    exit 0
  fi
  "${compose[@]}" stop api worker caddy
  # After a power cut it can still be at the version that was being installed.
  [[ "$original_checkout" == "$deployed_commit" ]] ||
    git switch --quiet --detach "$deployed_commit"
  if [[ "$migrated" == "1" ]]; then
    # A failure from here on leaves the services stopped.
    schema_migration_started=1
    "${compose[@]}" run --rm --no-deps api alembic downgrade "$deployed_db_revision"
    schema_migration_started=0
  fi
  docker tag "$deployed_api_image" metaharmonizer-api:rollback
  docker tag "$deployed_web_image" metaharmonizer-web:rollback
  rollback_tags_ready=1
  runtime_may_have_changed=1
  if systemctl is-enabled --quiet "$kb_timer"; then
    kb_timer_was_active=1
    kb_timer_is_stopped=1
  fi
  deployment_succeeded=1
  recover_deployment || fail "The recorded version did not come back healthy; see docker compose logs api"
  log "Recovered"
  exit 0
fi

[[ "$original_checkout" == "$deployed_commit" ]] ||
  fail "Checkout revision does not match the recorded deployment state"
[[ "$current_api_image" == "$deployed_api_image" ]] ||
  fail "Running API image does not match the recorded deployment state"
[[ "$current_worker_image" == "$deployed_api_image" ]] ||
  fail "Running worker image does not match the recorded deployment state"
[[ "$current_db_revision" == "$deployed_db_revision" ]] ||
  fail "Database revision does not match the recorded deployment state"

if [[ ! "$deployed_web_revision" =~ ^(legacy|unknown)$ &&
      "$deployed_web_revision" != "$deployed_commit" ]]; then
  fail "Recorded web revision does not match the deployed commit"
fi
if ! web_revision_matches "$deployed_web_revision"; then
  fail "Served web revision does not match the recorded deployment state"
fi

if [[ "$target_commit" == "$deployed_commit" ]]; then
  verify_public_readiness ||
    fail "Recorded deployment is not publicly ready"
  deployment_succeeded=1
  log "Revision ${target_commit} is already deployed and matches live image state"
  exit 0
fi

running_release="${deployed_release:-$(
  git describe --tags --exact-match --match 'v[0-9]*' "$deployed_commit" 2>/dev/null || true
)}"
new_release="$target_release"
if [[ "$mode" == "rollback" && -z "$new_release" && "$target_commit" == "$previous_commit" ]]; then
  new_release="$previous_release"
fi
target_schema_head="$(schema_head "$target_commit")"
[[ "$target_schema_head" =~ ^[0-9a-f]+$ ]] ||
  fail "Target must have exactly one newest Alembic revision"

if [[ "$mode" =~ ^(deploy|schema)$ && -n "$target_release" ]]; then
  if [[ -z "$running_release" ]]; then
    problem "The running version is not a release, so docs/upgrading.md cannot say whether it can be upgraded to ${target_release}"
  elif ! upgrade_listed "$running_release" "$target_release"; then
    problem "docs/upgrading.md does not list an upgrade from ${running_release} to ${target_release}"
  fi
  if [[ "$mode" == "deploy" && "$target_schema_head" != "$current_db_revision" ]]; then
    # Rehearsed with the upgrade, so nobody has to type the revisions.
    mode="schema"
    expected_schema_from="$current_db_revision"
    expected_schema_to="$target_schema_head"
  fi
fi

if [[ "$mode" =~ ^(deploy|schema)$ ]]; then
  git merge-base --is-ancestor "$deployed_commit" "$target_commit" ||
    fail "Forward deployment cannot move behind the recorded live revision"

  migration_changes="$(
    git diff --name-only "$deployed_commit" "$target_commit" -- \
      backend/alembic.ini backend/alembic backend/app/db.py
  )"
  if [[ "$mode" == "deploy" && -n "$migration_changes" && -z "$target_release" ]]; then
    printf '%s\n' "$migration_changes" >&2
    fail "Routine deploy refuses schema-related changes; use the reviewed migration procedure"
  elif [[ "$mode" == "schema" ]]; then
    [[ "$expected_schema_from" =~ ^[0-9a-f]+$ &&
       "$expected_schema_to" =~ ^[0-9a-f]+$ ]] ||
      fail "Expected Alembic revisions have an invalid format"
    [[ "$current_db_revision" == "$expected_schema_from" ]] ||
      fail "Live database revision does not match the reviewed migration source"
    [[ -n "$migration_changes" ]] ||
      fail "Schema mode requires a reviewed migration-related change"
    knows_revision "$target_commit" "$expected_schema_to" ||
      fail "Target does not contain the reviewed migration target"
  fi
else
  git merge-base --is-ancestor "$target_commit" "$deployed_commit" ||
    fail "Rollback target must be an ancestor of the recorded live revision"
fi

if knows_revision "$target_commit" "$current_db_revision"; then
  [[ -z "$undo_from" ]] ||
    fail "Target knows the live database revision ${current_db_revision}, so there is no migration to undo; leave out the Alembic revisions"
elif [[ "$mode" != "rollback" ]]; then
  fail "Target does not support the live database revision ${current_db_revision}"
else
  # The target could not start on this schema: its API runs its own migrations
  # first, and Alembic stops at a revision it does not know.
  log "Migrations to undo before ${requested_ref} can run:"
  list_migrations "$target_commit" "$deployed_commit"
  [[ -z "$irreversible" ]] ||
    fail "No way back to ${requested_ref} by rollback, because these migrations cannot be undone:${irreversible}. Restore the backup taken before the upgrade instead (docs/upgrading.md)"
  [[ "$undo_from" == "$current_db_revision" && "$undo_to" == "$target_schema_head" ]] ||
    fail "Target does not support the live database revision ${current_db_revision}. To undo the migrations above and roll back, run: --rollback ${requested_ref} ${current_db_revision} ${target_schema_head}"
fi

retained_target=0
target_web_revision="$target_commit"
if [[ "$mode" == "rollback" ]]; then
  if [[ "$target_commit" == "$previous_commit" ]] &&
     docker image inspect "$previous_api_image" >/dev/null 2>&1 &&
     docker image inspect "$previous_web_image" >/dev/null 2>&1; then
    retained_target=1
    target_web_revision="$previous_web_revision"
  elif ! git grep -q "SOURCE_COMMIT" "$target_commit" -- backend/Dockerfile ||
       ! git grep -q "SOURCE_COMMIT" "$target_commit" -- frontend/Dockerfile; then
    fail "Rollback target has no retained images and predates release identity labels"
  fi
fi

expected_target_db_revision="$current_db_revision"
if [[ "$mode" == "schema" ]]; then
  expected_target_db_revision="$expected_schema_to"
elif [[ -n "$undo_to" ]]; then
  expected_target_db_revision="$undo_to"
fi

log "Action: ${mode}"
log "Current deployed revision: ${deployed_commit}${running_release:+ (${running_release})}"
log "Target mainline revision: ${target_commit}${target_release:+ (${target_release})}"
log "Current database revision: ${current_db_revision}"
if [[ "$retained_target" == "1" ]]; then
  log "Rollback source: exact retained image IDs"
elif [[ "$mode" == "rollback" ]]; then
  log "Rollback source: images built again, so packages may be newer than in the original ones"
fi
if [[ "$mode" == "schema" ]]; then
  log "Database revision afterwards: ${expected_schema_to}, by these migrations:"
  list_migrations "$deployed_commit" "$target_commit"
fi
if [[ "$mode" == "schema" && -n "$irreversible" ]]; then
  [[ "${DEPLOY_ACCEPT_NO_ROLLBACK:-0}" == "1" ]] ||
    problem "No way back by rollback, because these migrations cannot be undone:${irreversible}. Only restoring the backup would bring ${running_release:-the running version} back, without anything written since. Set DEPLOY_ACCEPT_NO_ROLLBACK=1 to accept that"
elif [[ "$mode" != "rollback" ]]; then
  log "Rollback: possible on this host until another deployment replaces the retained images"
fi

check_env_accepted
check_federation_key

if [[ "$dry_run" == "1" ]]; then
  verify_public_readiness ||
    fail "Current deployment is not publicly ready"
  report_knowledge_base
  [[ "$mode" == "rollback" ]] || report_settings
  report_running_work
  report_backup
  report_disk
  ((problems == 0)) ||
    fail "${problems} problem(s) to solve before this deployment; nothing was changed"
  deployment_succeeded=1
  log "Dry run passed; no backup, build, checkout, or service change was made"
  exit 0
fi

install_file_atomically "${BASH_SOURCE[0]}" "$stable_tool"

if systemctl is-active --quiet "$kb_timer"; then
  kb_timer_was_active=1
  kb_timer_is_stopped=1
  sudo systemctl stop "$kb_timer"
fi
wait_for_service_inactive "$kb_service" ||
  fail "Timed out waiting for ${kb_service} to stop"

log "Creating and remotely verifying the required pre-deployment backup"
sudo systemctl start "$backup_service"
[[ "$(systemctl show "$backup_service" -p Result --value)" == "success" ]] ||
  fail "Backup service did not report a successful result"
[[ "$(systemctl show "$backup_service" -p ExecMainStatus --value)" == "0" ]] ||
  fail "Backup service exited unsuccessfully"

docker tag "$deployed_api_image" metaharmonizer-api:rollback
docker tag "$deployed_web_image" metaharmonizer-web:rollback
rollback_tags_ready=1

runtime_may_have_changed=1
log "Stopping application services before changing tracked release inputs"
"${compose[@]}" stop api worker caddy

git switch --quiet --detach "$target_commit"
checkout_changed=1

if [[ "$retained_target" == "1" ]]; then
  docker tag "$previous_api_image" metaharmonizer-api:latest
  docker tag "$previous_web_image" metaharmonizer-web:latest
  new_api_image="$previous_api_image"
  new_web_image="$previous_web_image"
else
  export SOURCE_COMMIT="$target_commit"
  log "Building exact target images with revision labels"
  "${compose[@]}" build api web

  new_api_image="$(image_id metaharmonizer-api:latest)"
  new_web_image="$(image_id metaharmonizer-web:latest)"
  [[ "$(image_revision "$new_api_image")" == "$target_commit" ]] ||
    fail "Built API image lacks the expected revision label"
  [[ "$(image_revision "$new_web_image")" == "$target_commit" ]] ||
    fail "Built web image lacks the expected revision label"
fi

log "Running target-image preflight checks"
"${compose[@]}" run --rm --no-deps api python -m pip check
"${compose[@]}" run --rm --no-deps api \
  python -m scripts.kb_probe
"${compose[@]}" run --rm --no-deps api \
  sh -c 'test "$(alembic heads | awk '\''NF {print $1; exit}'\'')" = "'"$expected_target_db_revision"'"'

log "Beginning controlled application cutover"
if [[ "$mode" == "schema" ]]; then
  schema_migration_started=1
  "${compose[@]}" run --rm --no-deps api \
    alembic upgrade "$expected_schema_to"
elif [[ -n "$undo_to" ]]; then
  schema_migration_started=1
  # Only the newer image knows the migrations to undo.
  docker tag "$deployed_api_image" metaharmonizer-api:latest
  "${compose[@]}" run --rm --no-deps api \
    alembic downgrade "$undo_to"
  docker tag "$new_api_image" metaharmonizer-api:latest
else
  "${compose[@]}" run --rm --no-deps api alembic upgrade head
fi
clear_web_revision_marker
"${compose[@]}" run --rm web
"${compose[@]}" up -d --no-deps --force-recreate api worker caddy

log "Verifying live image identity and public readiness"
wait_healthy || fail "API and worker did not become healthy"
wait_public || fail "Public readiness did not recover"
live_api_image="$(running_service_image api)"
live_worker_image="$(running_service_image worker)"
[[ "$live_api_image" == "$new_api_image" ]] ||
  fail "Running API container does not use the target image"
[[ "$live_worker_image" == "$new_api_image" ]] ||
  fail "Running worker container does not use the target image"
web_revision_matches "$target_web_revision" ||
  fail "Caddy is not serving the target web revision"
verify_public_readiness ||
  fail "Public readiness response did not report status=ok"

log "Running mandatory production audit"
"${compose[@]}" exec -T api \
  python -m scripts.production_audit --origin "${DEPLOY_BASE_URL%/}"

final_db_revision="$(database_revision)"
[[ "$final_db_revision" == "$expected_target_db_revision" ]] ||
  fail "Database revision does not match the expected deployment target"

finalize_checkout
restart_kb_timer
success_tool_source="$repo_root/scripts/deploy_revision.sh"
if [[ "$mode" == "rollback" ]]; then
  success_tool_source="$stable_tool"
fi
commit_success_state "$success_tool_source" \
  "$target_commit" "$new_api_image" "$new_web_image" \
  "$final_db_revision" "$target_web_revision" \
  "$deployed_commit" "$deployed_api_image" "$deployed_web_image" \
  "$deployed_db_revision" "$deployed_web_revision" \
  "$new_release" "$deployed_release"

if [[ "${DEPLOY_POST_PRUNE:-1}" == "1" ]]; then
  keep_gb="${DEPLOY_BUILD_CACHE_KEEP_GB:-2}"
  log "Reclaiming dangling Docker images and trimming build cache to ${keep_gb}GB (preserving rollback tags)"
  docker image prune -f >/dev/null 2>&1 ||
    log "Warning: post-deploy dangling image prune failed (non-fatal)"
  docker builder prune -f --keep-storage "${keep_gb}GB" >/dev/null 2>&1 ||
    log "Warning: post-deploy build cache prune failed (non-fatal)"
fi

log "Deployment succeeded"
log "Revision: ${target_commit}"
log "API image: ${new_api_image}"
log "Web image: ${new_web_image}"
log "Rollback tags: metaharmonizer-api:rollback, metaharmonizer-web:rollback"
