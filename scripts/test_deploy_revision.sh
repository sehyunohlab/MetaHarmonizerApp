#!/usr/bin/env bash
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

repo="$tmp/repo"
origin="$tmp/origin.git"
mocks="$tmp/mocks"
state="$tmp/state"
mkdir -p "$repo/scripts" "$repo/backend/alembic/versions" "$repo/backend/app/core" "$repo/backend/scripts" "$mocks"

cp "$source_root/scripts/deploy_revision.sh" "$repo/scripts/"
cp "$source_root/scripts/deploy_kb_bundle.sh" "$repo/scripts/"
printf 'revision = "abc123"\n' >"$repo/backend/alembic/versions/initial.py"
printf '# allow anything\n' >"$repo/backend/app/core/settings.py"
printf '# skips federation without FEDERATION_PRIVATE_KEY\n' >"$repo/backend/scripts/production_audit.py"
printf 'name: test\nservices: {}\n' >"$repo/docker-compose.yml"
printf 'services: {}\n' >"$repo/docker-compose.prod.yml"

cat >"$mocks/docker" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail

args=" $* "
state="${MOCK_DOCKER_STATE:?}"
printf 'docker %s\n' "$*" >>"${MOCK_COMMAND_LOG:?}"

read_state() {
  local key="$1"
  local fallback="$2"
  if [[ -f "$state/$key" ]]; then
    cat "$state/$key"
  else
    printf '%s\n' "$fallback"
  fi
}

resolve_image() {
  local kind="$1"
  local reference="$2"
  case "$reference" in
    metaharmonizer-api:latest)
      read_state latest_api "$MOCK_API_IMAGE"
      ;;
    metaharmonizer-api:rollback)
      read_state rollback_api "$MOCK_API_IMAGE"
      ;;
    metaharmonizer-web:latest)
      read_state latest_web "$MOCK_WEB_IMAGE"
      ;;
    metaharmonizer-web:rollback)
      read_state rollback_web "$MOCK_WEB_IMAGE"
      ;;
    *)
      printf '%s\n' "$reference"
      ;;
  esac
}

if [[ "$1" == "compose" ]]; then
  if [[ "$args" == *" version "* ]]; then
    exit 0
  fi
  if [[ "$args" == *" ps -q api "* ]]; then
    printf 'api-container\n'
    exit 0
  fi
  if [[ "$args" == *" ps -q worker "* ]]; then
    printf 'worker-container\n'
    exit 0
  fi
  if [[ "$args" == *" exec -T api alembic current "* ]]; then
    printf '%s (head)\n' "$(read_state db_revision "$MOCK_DB_REVISION")"
    exit 0
  fi
  if [[ "$args" == *" alembic upgrade "* || "$args" == *" alembic downgrade "* ]]; then
    printf 'migration run by %s\n' "$(read_state latest_api "$MOCK_API_IMAGE")" \
      >>"$MOCK_COMMAND_LOG"
    [[ "${!#}" == "head" ]] || printf '%s\n' "${!#}" >"$state/db_revision"
    exit 0
  fi
  if [[ "$args" == *"SELECT version_num FROM alembic_version "* ]]; then
    read_state db_revision "$MOCK_DB_REVISION"
    exit 0
  fi
  if [[ "$args" == *"SELECT count(*) FROM job_runs "* ]]; then
    printf '%s\n' "${MOCK_JOBS:-0}"
    exit 0
  fi
  if [[ "$args" == *" scripts.production_audit "* ]]; then
    test "${MOCK_AUDIT_FAIL:-0}" != "1"
    exit
  fi
  if [[ "$args" == *" exec -T caddy "* ]]; then
    if [[ -s "$state/served_web_revision" ]]; then
      cat "$state/served_web_revision"
    fi
    exit 0
  fi
  if [[ "$args" == *" web-volume-init "* ]]; then
    : >"$state/served_web_revision"
    exit 0
  fi
  if [[ "$args" == *" build api web "* ]]; then
    printf '%s\n' "$MOCK_BUILT_API_IMAGE" >"$state/latest_api"
    printf '%s\n' "$MOCK_BUILT_WEB_IMAGE" >"$state/latest_web"
    exit 0
  fi
  if [[ "$args" == *" run --rm web "* ]]; then
    latest_web="$(read_state latest_web "$MOCK_WEB_IMAGE")"
    if [[ "$latest_web" == "${MOCK_LEGACY_WEB_IMAGE:-}" ]]; then
      : >"$state/served_web_revision"
    elif [[ "$latest_web" == "${MOCK_UNLABELLED_WEB_IMAGE:-}" ]]; then
      printf 'unknown\n' >"$state/served_web_revision"
    else
      printf '%s\n' "$MOCK_IMAGE_REVISION" >"$state/served_web_revision"
    fi
    exit 0
  fi
  if [[ "$args" == *" up -d "* ]]; then
    read_state latest_api "$MOCK_API_IMAGE" >"$state/running_api"
    printf 'running\n' >"$state/services"
    exit 0
  fi
  if [[ "$args" == *" stop api worker caddy "* ]]; then
    printf 'stopped\n' >"$state/services"
    exit 0
  fi
  if [[ "$args" == *" python -c import app.core.settings "* ]]; then
    # Run by the running image, with the new version's code mounted.
    source="$(sed -nE 's|.* -v ([^ ]*):/app/app:ro .*|\1|p' <<<"$args")"
    ! grep -q 'refuse GUESTS' "$source/core/settings.py" || ! grep -q '^GUESTS=true' .env || {
      printf '%s\n' 'Traceback' 'pydantic ValidationError: 1 validation error for Settings' \
        "  Value error, GUESTS must be false [type=value_error, input_value='a secret', input_type=str]" \
        '    For further information visit https://errors.pydantic.dev/2/v/value_error'
      exit 1
    }
    exit 0
  fi
  exit 0
fi

if [[ "$1" == "inspect" ]]; then
  if [[ "$args" == *"State.Health.Status"* ]]; then
    printf 'healthy\n'
  else
    read_state running_api "$MOCK_API_IMAGE"
  fi
  exit 0
fi

if [[ "$1" == "image" && "$2" == "inspect" ]]; then
  if [[ "$args" == *"org.opencontainers.image.revision"* ]]; then
    printf '%s\n' "$MOCK_IMAGE_REVISION"
    exit 0
  fi
  if [[ "$args" == *" {{.Id}} "* ]]; then
    reference="${!#}"
    resolve_image web "$reference"
  fi
  exit 0
fi

if [[ "$1" == "info" ]]; then
  printf '/var/lib/docker\n'
  exit 0
fi

if [[ "$1" == "image" && "$2" == "prune" ]]; then
  exit 0
fi

if [[ "$1" == "builder" && "$2" == "prune" ]]; then
  exit 0
fi

if [[ "$1" == "tag" ]]; then
  source_image="$2"
  destination="$3"
  case "$destination" in
    metaharmonizer-api:latest)
      resolve_image api "$source_image" >"$state/latest_api"
      ;;
    metaharmonizer-api:rollback)
      resolve_image api "$source_image" >"$state/rollback_api"
      ;;
    metaharmonizer-web:latest)
      resolve_image web "$source_image" >"$state/latest_web"
      ;;
    metaharmonizer-web:rollback)
      resolve_image web "$source_image" >"$state/rollback_web"
      ;;
  esac
  exit 0
fi

printf 'Unexpected docker invocation: %s\n' "$*" >&2
exit 1
EOF

cat >"$mocks/curl" <<'EOF'
#!/usr/bin/env bash
if [[ "${!#}" == *"/releases/download/"* ]]; then
  printf 'curl %s\n' "${!#}" >>"${MOCK_COMMAND_LOG:?}"
  [[ "${MOCK_KB_MISSING:-0}" != "1" ]] || exit 22
  exit 0
fi
# The site answers while the API was started last, not stopped.
[[ "$(cat "${MOCK_DOCKER_STATE:?}/services" 2>/dev/null)" != "stopped" ]] || exit 22
printf '{"ready":true,"checks":{"postgres":"ok","redis":"ok","ontology_kb":"ok"}}\n'
EOF

cat >"$mocks/df" <<'EOF'
#!/usr/bin/env bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
printf '/dev/root 200000000 0 %s 50%% /\n' "$((${MOCK_FREE_GB:-100} * 1024 * 1024))"
EOF

cat >"$mocks/sudo" <<'EOF'
#!/usr/bin/env bash
printf 'sudo %s\n' "$*" >>"${MOCK_COMMAND_LOG:?}"
exit 0
EOF
cat >"$mocks/systemctl" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'systemctl %s\n' "$*" >>"${MOCK_COMMAND_LOG:?}"
if [[ "$1" == "is-active" ]]; then
  [[ "${!#}" == *".timer" ]]
  exit
fi
if [[ "$1" == "show" && "$*" == *"ExecStart"* ]]; then
  printf '{ path=%s/bin/deploy_kb_bundle.sh ; }\n' "$DEPLOY_STATE_DIR"
elif [[ "$1" == "show" && "$*" == *"ExecMainStatus"* ]]; then
  printf '0\n'
elif [[ "$1" == "show" ]]; then
  printf 'success\n'
fi
EOF
cat >"$mocks/flock" <<'EOF'
#!/usr/bin/env bash
test "${MOCK_LOCK_BUSY:-0}" != "1"
EOF
chmod +x "$mocks"/*

export PATH="$mocks:$PATH"
export MOCK_API_IMAGE="sha256:api-live"
export MOCK_WEB_IMAGE="sha256:web-live"
export MOCK_DB_REVISION="abc123"
export MOCK_DOCKER_STATE="$tmp/docker-state"
export MOCK_COMMAND_LOG="$tmp/commands.log"
export MOCK_BUILT_API_IMAGE="sha256:api-built"
export MOCK_BUILT_WEB_IMAGE="sha256:web-built"
export DEPLOY_BASE_URL="https://example.test"
export DEPLOY_STATE_DIR="$state"
export DEPLOY_BACKUP_MARKER="$tmp/last-backup"
mkdir -p "$MOCK_DOCKER_STATE"
touch "$DEPLOY_BACKUP_MARKER"

cd "$repo"
printf '.env\n' >.gitignore
printf 'COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml\n' >.env
kb_a=$(printf 'a%.0s' {1..64}) kb_b=$(printf 'b%.0s' {1..64})
printf 'KB_BUNDLE_SHA256=%s\n' "$kb_a" | tee .env.example >>.env
git init --initial-branch=main >/dev/null
git config user.name "Deployment Test"
git config user.email "deployment-test@example.test"
git add .
git commit -m "base" >/dev/null
base_commit="$(git rev-parse HEAD)"

printf 'live\n' >README.md
git add README.md
git commit -m "live" >/dev/null
live_commit="$(git rev-parse HEAD)"
export MOCK_IMAGE_REVISION="$live_commit"
printf '%s\n' "$MOCK_API_IMAGE" >"$MOCK_DOCKER_STATE/running_api"
printf '%s\n' "$MOCK_WEB_IMAGE" >"$MOCK_DOCKER_STATE/latest_web"
printf '%s\n' "$live_commit" >"$MOCK_DOCKER_STATE/served_web_revision"

git init --bare "$origin" >/dev/null
git remote add origin "$origin"
git push --set-upstream origin main >/dev/null
export MOCK_WEB_REVISION="$live_commit"

expect_failure() {
  if "$@" >/dev/null 2>&1; then
    printf 'Expected command to fail: %s\n' "$*" >&2
    exit 1
  fi
}

bash scripts/deploy_revision.sh --record-current "$live_commit"
grep -Fxq "commit=$live_commit" "$state/current.env"
grep -Fxq "api_image=$MOCK_API_IMAGE" "$state/current.env"
grep -Fxq "web_revision=$live_commit" "$state/current.env"

DEPLOY_DRY_RUN=1 bash scripts/deploy_revision.sh "$live_commit"
expect_failure env DEPLOY_DRY_RUN=1 \
  bash scripts/deploy_revision.sh --rollback "$base_commit"

sed -i \
  -e "s/^previous_commit=.*/previous_commit=$base_commit/" \
  -e "s/^previous_api_image=.*/previous_api_image=sha256:api-base/" \
  -e "s/^previous_web_image=.*/previous_web_image=sha256:web-base/" \
  -e "s/^previous_alembic_revision=.*/previous_alembic_revision=abc123/" \
  -e "s/^previous_web_revision=.*/previous_web_revision=legacy/" \
  "$state/current.env"
rollback_output="$(
  DEPLOY_DRY_RUN=1 bash scripts/deploy_revision.sh --rollback "$base_commit"
)"
printf '%s' "$rollback_output" | grep -q 'exact retained image IDs'

cp "$state/current.env" "$tmp/live-state.env"
export MOCK_LEGACY_WEB_IMAGE="sha256:web-base"
expect_failure env MOCK_AUDIT_FAIL=1 \
  bash scripts/deploy_revision.sh --rollback "$base_commit"
test "$(git rev-parse HEAD)" = "$live_commit"
grep -Fxq "commit=$live_commit" "$state/current.env"
grep -Fxq "$MOCK_API_IMAGE" "$MOCK_DOCKER_STATE/running_api"
grep -Fxq "$live_commit" "$MOCK_DOCKER_STATE/served_web_revision"

bash scripts/deploy_revision.sh --rollback "$base_commit"
test "$(git rev-parse HEAD)" = "$base_commit"
grep -Fxq "commit=$base_commit" "$state/current.env"
grep -Fxq "previous_commit=$live_commit" "$state/current.env"
grep -Fxq "sha256:api-base" "$MOCK_DOCKER_STATE/running_api"
test ! -s "$MOCK_DOCKER_STATE/served_web_revision"

cp "$tmp/live-state.env" "$state/current.env"
git switch --quiet main
printf '%s\n' "$MOCK_API_IMAGE" >"$MOCK_DOCKER_STATE/running_api"
printf '%s\n' "$MOCK_WEB_IMAGE" >"$MOCK_DOCKER_STATE/latest_web"
printf '%s\n' "$live_commit" >"$MOCK_DOCKER_STATE/served_web_revision"

printf 'future\n' >>README.md
git add README.md
git commit -m "future application change" >/dev/null
future_commit="$(git rev-parse HEAD)"
git push origin main >/dev/null
git switch --quiet --detach "$live_commit"
DEPLOY_DRY_RUN=1 bash scripts/deploy_revision.sh "$future_commit"

printf 'sha256:unexpected\n' >"$MOCK_DOCKER_STATE/running_api"
expect_failure env DEPLOY_DRY_RUN=1 \
  bash scripts/deploy_revision.sh "$future_commit"
printf '%s\n' "$MOCK_API_IMAGE" >"$MOCK_DOCKER_STATE/running_api"

>"$MOCK_DOCKER_STATE/served_web_revision"
expect_failure env DEPLOY_DRY_RUN=1 \
  bash scripts/deploy_revision.sh "$future_commit"
printf '%s\n' "$live_commit" >"$MOCK_DOCKER_STATE/served_web_revision"

MOCK_LOCK_BUSY=1 \
  expect_failure env DEPLOY_DRY_RUN=1 \
  bash scripts/deploy_revision.sh "$future_commit"

touch backend/untracked-build-input.py
expect_failure env DEPLOY_DRY_RUN=1 \
  bash scripts/deploy_revision.sh "$future_commit"
rm backend/untracked-build-input.py

export MOCK_BUILT_API_IMAGE="sha256:api-future"
export MOCK_BUILT_WEB_IMAGE="sha256:web-future"
export MOCK_IMAGE_REVISION="$future_commit"
bash scripts/deploy_revision.sh "$future_commit"
test "$(git rev-parse HEAD)" = "$future_commit"
grep -Fxq "commit=$future_commit" "$state/current.env"
grep -Fxq "previous_commit=$live_commit" "$state/current.env"
grep -Fxq "$MOCK_BUILT_API_IMAGE" "$MOCK_DOCKER_STATE/running_api"
grep -Fxq "$future_commit" "$MOCK_DOCKER_STATE/served_web_revision"
grep -q 'docker image prune -f' "$MOCK_COMMAND_LOG"
grep -q 'docker builder prune -f --keep-storage 2GB' "$MOCK_COMMAND_LOG"

printf 'revision = "def456"\ndown_revision = "abc123"\n\n\ndef downgrade():\n    pass\n' \
  >backend/alembic/versions/new_revision.py
git add backend/alembic/versions/new_revision.py
git commit -m "schema migration" >/dev/null
migration_commit="$(git rev-parse HEAD)"
git push origin main >/dev/null
git switch --quiet --detach "$future_commit"
expect_failure env DEPLOY_DRY_RUN=1 \
  bash scripts/deploy_revision.sh "$migration_commit"
DEPLOY_DRY_RUN=1 bash scripts/deploy_revision.sh \
  --schema "$migration_commit" abc123 def456

export MOCK_BUILT_API_IMAGE="sha256:api-schema"
export MOCK_BUILT_WEB_IMAGE="sha256:web-schema"
export MOCK_IMAGE_REVISION="$migration_commit"
expect_failure env MOCK_AUDIT_FAIL=1 \
  bash scripts/deploy_revision.sh \
  --schema "$migration_commit" abc123 def456
test "$(git rev-parse HEAD)" = "$future_commit"
grep -Fxq "commit=$future_commit" "$state/current.env"
grep -q 'alembic upgrade def456' "$MOCK_COMMAND_LOG"
grep -q 'sudo systemctl stop metaharmonizer-kb-update.timer' "$MOCK_COMMAND_LOG"
test "$(grep -c 'stop api worker caddy' "$MOCK_COMMAND_LOG")" -ge 2
grep -Fxq "$MOCK_BUILT_API_IMAGE" "$MOCK_DOCKER_STATE/running_api"
grep -Fxq "$migration_commit" "$MOCK_DOCKER_STATE/served_web_revision"

export MOCK_API_IMAGE="$MOCK_BUILT_API_IMAGE"
export MOCK_WEB_IMAGE="$MOCK_BUILT_WEB_IMAGE"
export MOCK_DB_REVISION="def456"
printf '%s\n' "$MOCK_API_IMAGE" >"$MOCK_DOCKER_STATE/running_api"
printf '%s\n' "$MOCK_WEB_IMAGE" >"$MOCK_DOCKER_STATE/latest_web"
printf '%s\n' "$migration_commit" >"$MOCK_DOCKER_STATE/served_web_revision"
git switch --quiet --detach "$migration_commit"
printf 'running\n' >"$MOCK_DOCKER_STATE/services"
bash scripts/deploy_revision.sh \
  --finalize-schema "$migration_commit" "$MOCK_DB_REVISION"
grep -Fxq "commit=$migration_commit" "$state/current.env"
grep -Fxq "alembic_revision=$MOCK_DB_REVISION" "$state/current.env"
grep -Fxq "web_revision=$migration_commit" "$state/current.env"

# --- Upgrades between releases ---------------------------------------------
# An installation of v1.0.0 as the guide builds it: images without a commit
# label, state never recorded. Its audit needs a federation key. v1.1.0 adds a
# migration, changes settings and the knowledge base. v1.2.0 adds a migration
# that cannot be undone.
case_name=""
check() { case_name="$1"; : >"$MOCK_COMMAND_LOG"; }
tool() { bash "$source_root/scripts/deploy_revision.sh" "$@" >"$tmp/out" 2>&1; }
die() {
  printf 'FAIL [%s]: %s\n--- output\n' "$case_name" "$*" >&2
  cat "$tmp/out" >&2
  exit 1
}
says() { grep -qF -- "$1" "$tmp/out" || die "the output lacks: $1"; }
ran() { grep -qF -- "$1" "$MOCK_COMMAND_LOG" || die "never ran: $1"; }
never_ran() { ! grep -qF -- "$1" "$MOCK_COMMAND_LOG" || die "ran: $1"; }
recorded() { grep -Fxq -- "$1" "$state/current.env" || die "the record lacks: $1"; }
refused() { ! tool "$@" || die "was not refused"; }
export DEPLOY_REPO_ROOT="$repo"

git switch --quiet main
mkdir -p docs
printf '| From | To |\n|---|---|\n| v1.0.0 | v1.1.0 |\n| v1.1.0 | v1.2.0 |\n' >docs/upgrading.md
printf 'KB_BUNDLE_SHA256=%s\nKEPT=old\nDROPPED=1\n' "$kb_a" >.env.example
git show HEAD:backend/scripts/production_audit.py >"$tmp/audit.py"
printf '# always runs federation\n' >backend/scripts/production_audit.py
git add . && git commit --quiet -m "release 1.0.0" && git tag v1.0.0
cp "$tmp/audit.py" backend/scripts/production_audit.py
printf 'KB_BUNDLE_SHA256=%s\nKEPT=new # why\n# ADDED=\n' "$kb_b" >.env.example
printf '# refuse GUESTS\n' >backend/app/core/settings.py
cat >backend/alembic/versions/add_owner.py <<'EOF'
revision: str = "aaa111"
down_revision: str | None = "def456"


def upgrade():
    op.add_column("runs", sa.Column("owner", sa.Integer()))


def downgrade():
    op.drop_column("runs", "owner")
EOF
git add . && git commit --quiet -m "release 1.1.0" && git tag v1.1.0
cat >backend/alembic/versions/merge_names.py <<'EOF'
revision: str = "bbb222"
down_revision: str | None = "aaa111"


def upgrade():
    op.execute("UPDATE users SET name = lower(name)")


def downgrade():
    raise NotImplementedError("the original names are gone")
EOF
git add . && git commit --quiet -m "release 1.2.0" && git tag v1.2.0
git push --quiet origin main --tags
git switch --quiet --detach v1.0.0

rm -rf "$state" "$MOCK_DOCKER_STATE"
mkdir -p "$MOCK_DOCKER_STATE"
export MOCK_API_IMAGE="sha256:api-1.0" MOCK_WEB_IMAGE="sha256:web-1.0" MOCK_DB_REVISION="def456"
export MOCK_UNLABELLED_WEB_IMAGE="$MOCK_WEB_IMAGE"
printf 'unknown\n' >"$MOCK_DOCKER_STATE/served_web_revision"
printf 'DROPPED=1\nFEDERATION_PRIVATE_KEY=%s\n' "$RANDOM" >>.env
cp .env "$tmp/good.env"

check "a guide-built installation can be recorded"
tool --record-current v1.0.0 || die "exit $?"
recorded "release=v1.0.0"
recorded "web_revision=unknown"

check "without COMPOSE_FILE nothing runs"
sed -i '/^COMPOSE_FILE=/d' .env
refused v1.1.0
says "Set COMPOSE_FILE in $repo/.env first"
never_ran docker
cp "$tmp/good.env" .env

check "the dry run reports what the upgrade changes"
MOCK_JOBS=3 DEPLOY_DRY_RUN=1 tool v1.1.0 || die "exit $?"
says "Harmonizations waiting or running: 3"
says "Current deployed revision: $(git rev-parse v1.0.0) (v1.0.0)"
says "Database revision afterwards: aaa111"
says "add_owner.py: undoing it removes column runs.owner"
says "Rollback: possible on this host"
says "Knowledge base: changes from aaaaaaaaaaaa to bbbbbbbbbbbb"
says "New setting: ADDED"
says "Setting no longer used, but set in .env: DROPPED"
says "Changed default, which .env overrides if it sets it: KEPT, from 'old' to 'new'"
says "Last successful backup: 0 hours ago"
never_ran "compose stop"
never_ran "alembic upgrade"
never_ran "docker tag"

check "the dry run lists every problem at once"
rm "$DEPLOY_BACKUP_MARKER"
sed -i '/^FEDERATION_PRIVATE_KEY=/d' .env
printf 'GUESTS=true\n' >>.env
MOCK_KB_MISSING=1 MOCK_FREE_GB=20 DEPLOY_DRY_RUN=1 refused v1.2.0
cp "$tmp/good.env" .env
says "PROBLEM: v1.2.0 would not start with this .env"
says "GUESTS must be false"
says "PROBLEM: Set FEDERATION_PRIVATE_KEY in .env"
says "PROBLEM: docs/upgrading.md does not list an upgrade from v1.0.0 to v1.2.0"
says "merge_names.py (the original names are gone)"
says "PROBLEM: Knowledge base bbbbbbbbbbbb cannot be downloaded from GitHub"
says "PROBLEM: No successful backup is on record"
says "PROBLEM: Not enough free disk space"
says "7 problem(s) to solve before this deployment"
touch -d '3 days ago' "$DEPLOY_BACKUP_MARKER"
DEPLOY_DRY_RUN=1 refused v1.1.0
says "PROBLEM: The last successful backup is 72 hours old"
touch "$DEPLOY_BACKUP_MARKER"

check "an unlisted upgrade stops before it changes anything"
refused v1.2.0
says "does not list an upgrade from v1.0.0 to v1.2.0"
refused --schema v1.2.0 def456 bbb222
says "does not list an upgrade from v1.0.0 to v1.2.0"
refused --recover
says "there is nothing to recover"
never_ran "compose stop"

check "a setting that would fail the upgrade stops it while the site is up"
printf 'GUESTS=true\n' >>.env
refused v1.1.0
says "v1.1.0 would not start with this .env"
! grep -q 'a secret' "$tmp/out" || die "it printed a value from .env"
sed -i -e '/^GUESTS=/d' -e '/^FEDERATION_PRIVATE_KEY=/d' .env
refused v1.1.0
says "Set FEDERATION_PRIVATE_KEY in .env"
cp "$tmp/good.env" .env
never_ran "compose stop"

check "an upgrade that fails after its migration can be recovered from"
export MOCK_BUILT_API_IMAGE="sha256:api-1.1" MOCK_BUILT_WEB_IMAGE="sha256:web-1.1"
MOCK_IMAGE_REVISION="$(git rev-parse v1.1.0)"
export MOCK_IMAGE_REVISION
MOCK_AUDIT_FAIL=1 refused v1.1.0
says "run this tool with --recover"
grep -Fxq "aaa111" "$MOCK_DOCKER_STATE/db_revision" || die "the migration did not run"
cp "$state/current.env" "$tmp/recorded.env"
: >"$MOCK_COMMAND_LOG"
DEPLOY_DRY_RUN=1 tool --recover || die "exit $?"
never_ran "alembic downgrade"
tool --recover || die "exit $?"
ran "alembic downgrade def456"
[[ "$(grep -A1 'alembic downgrade def456' "$MOCK_COMMAND_LOG" | tail -n 1)" == "migration run by sha256:api-1.1" ]] ||
  die "an image without the migration ran the downgrade"
grep -Fxq "sha256:api-1.0" "$MOCK_DOCKER_STATE/running_api" || die "v1.0.0 is not running"
grep -Fxq "unknown" "$MOCK_DOCKER_STATE/served_web_revision" || die "v1.0.0's web files are not served"
cmp -s "$state/current.env" "$tmp/recorded.env" || die "the record changed"

check "a power cut during an upgrade can be recovered from"
MOCK_AUDIT_FAIL=1 refused v1.1.0
git switch --quiet --detach v1.1.0
printf 'running\n' >"$MOCK_DOCKER_STATE/services"
tool --recover || die "exit $?"
[[ "$(git rev-parse HEAD)" == "$(git rev-parse v1.0.0)" ]] || die "the checkout is not at v1.0.0"
grep -Fxq "def456" "$MOCK_DOCKER_STATE/db_revision" || die "the migration was not undone"
grep -Fxq "sha256:api-1.0" "$MOCK_DOCKER_STATE/running_api" || die "v1.0.0 is not running"

check "a listed upgrade runs its migration and stays on its tag"
tool v1.1.0 || die "exit $?"
ran "alembic upgrade aaa111"
ran "sudo systemctl start metaharmonizer-backup.service"
recorded "release=v1.1.0"
recorded "previous_release=v1.0.0"
recorded "alembic_revision=aaa111"
[[ "$(git rev-parse HEAD)" == "$(git rev-parse v1.1.0)" ]] || die "the checkout is not at v1.1.0"
[[ -z "$(git symbolic-ref --quiet HEAD)" ]] || die "the checkout is on a branch"

check "a rollback over a migration names the command that undoes it"
refused --rollback v1.0.0
says "add_owner.py: undoing it removes column runs.owner"
says "run: --rollback v1.0.0 aaa111 def456"
refused --rollback v1.0.0 aaa111 abc123
sed -i '/^FEDERATION_PRIVATE_KEY=/d' .env
refused --rollback v1.0.0 aaa111 def456
says "Set FEDERATION_PRIVATE_KEY in .env"
cp "$tmp/good.env" .env
never_ran "compose stop"

check "a rollback undoes the migration with the newer image"
tool --rollback v1.0.0 aaa111 def456 || die "exit $?"
ran "alembic downgrade def456"
[[ "$(grep -A1 'alembic downgrade def456' "$MOCK_COMMAND_LOG" | tail -n 1)" == "migration run by sha256:api-1.1" ]] ||
  die "the old image ran the downgrade"
grep -Fxq "sha256:api-1.0" "$MOCK_DOCKER_STATE/running_api" || die "v1.0.0 is not running"
recorded "release=v1.0.0"
recorded "alembic_revision=def456"
recorded "web_revision=unknown"
recorded "previous_release=v1.1.0"

check "an upgrade works again after the rollback"
tool v1.1.0 || die "exit $?"

check "a migration that cannot be undone needs consent"
refused v1.2.0
says "merge_names.py (the original names are gone)"
says "Set DEPLOY_ACCEPT_NO_ROLLBACK=1 to accept that"
never_ran "compose stop"
MOCK_IMAGE_REVISION="$(git rev-parse v1.2.0)"
MOCK_AUDIT_FAIL=1 DEPLOY_ACCEPT_NO_ROLLBACK=1 refused v1.2.0
refused --recover
says "These migrations cannot be undone: merge_names.py"
never_ran "alembic downgrade"
git switch --quiet --detach v1.2.0
printf 'running\n' >"$MOCK_DOCKER_STATE/services"
tool --finalize-schema v1.2.0 bbb222 || die "exit $?"
recorded "release=v1.2.0"
refused --rollback v1.1.0 bbb222 aaa111
says "No way back to v1.1.0 by rollback"
never_ran "alembic downgrade"

printf 'deployment state tests passed\n'
