#!/usr/bin/env bash
# Run deploy_kb_bundle.sh against stand-ins for curl, docker and flock.
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
repo="$tmp/repo" mocks="$tmp/mocks" release="$tmp/release"
mkdir -p "$repo/scripts" "$mocks" "$release"
cp "$source_root/scripts/deploy_kb_bundle.sh" "$repo/scripts/"

# curl stand-in: serves the kb-latest assets in $MOCK_RELEASE by file name.
cat >"$mocks/curl" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
out='' url='' previous=''
for arg in "$@"; do
  if [[ $previous == -o ]]; then out=$arg; fi
  if [[ $arg == https://* ]]; then url=$arg; fi
  previous=$arg
done
printf 'curl %s\n' "${url##*/}" >>"${MOCK_LOG:?}"
[[ -f ${MOCK_RELEASE:?}/${url##*/} ]] || exit 22
cp "$MOCK_RELEASE/${url##*/}" "$out"
EOF
# docker stand-in: healthy services on an external database (the bundled postgres
# service is not running); the API's current snapshot is its KB_BUNDLE_SHA256.
# MOCK_FAIL=probe|snapshot fails that validation step. MOCK_TERM_ON_SWITCH names
# a marker file: the first api/worker switch then sends SIGTERM to the updater.
cat >"$mocks/docker" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'docker %s\n' "$*" >>"${MOCK_LOG:?}"
case " $* " in
  *" ps -q api "*) echo api-container ;;
  *" ps -q worker "*) echo worker-container ;;
  *" inspect "*) echo healthy ;;
  *" scripts.kb_probe "*) [[ ${MOCK_FAIL:-} != probe ]] ;;
  *" up -d "*)
    printf 'switched to %s\n' "$(sed -n 's/^ENGINE_CACHE_VOLUME=//p' .env | tail -1)" >>"$MOCK_LOG"
    if [[ -n ${MOCK_TERM_ON_SWITCH:-} && ! -e $MOCK_TERM_ON_SWITCH ]]; then
      : >"$MOCK_TERM_ON_SWITCH"
      kill -TERM "$PPID"
    fi
    ;;
  *" exec -T postgres "*) echo 'service "postgres" is not running' >&2; exit 1 ;;
  *" exec -T api python "*)
    if [[ ${MOCK_FAIL:-} == snapshot ]]; then echo stale; else sed -n 's/^KB_BUNDLE_SHA256=//p' .env | tail -1; fi
    ;;
esac
EOF
printf '#!/usr/bin/env bash\n' >"$mocks/flock"
chmod +x "$mocks"/*

export PATH="$mocks:$PATH" MOCK_RELEASE="$release" MOCK_LOG="$tmp/log"
export KB_DEPLOY_REPO_ROOT="$repo" KB_DEPLOY_STATE_DIR="$tmp/state" KB_DEPLOY_LOCK_FILE="$tmp/deploy.lock"

sha_of() { sha256sum "$1" | awk '{print $1}'; }
pin() { printf 'KB_BUNDLE_SHA256=%s  # integrity check of the current bundle\n' "$1" >.env.example; }
publish() {
  printf '%s\n' "$1" >"$release/kb_offline_bundle.tar.gz"
  printf '%s  kb_offline_bundle.tar.gz\n' "${2:-$(sha_of "$release/kb_offline_bundle.tar.gz")}" \
    >"$release/kb_offline_bundle.sha256"
}
merge_pin() {
  (
    cd "$tmp/maintainer"
    pin "$1"
    git commit --quiet -am "chore(kb): bump KB_BUNDLE_SHA256 after KB refresh"
    git push --quiet origin main
  )
}
# What production runs on: its .env and the release record a rollout writes.
live_install() {
  cat "$repo/.env" "$tmp/state/current.sha256" "$tmp/state/releases" "$tmp/state/previous-volumes"
}
fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  for file in log out err; do printf -- '--- %s\n' "$file" >&2; cat "$tmp/$file" >&2 || true; done
  exit 1
}
deploy() {
  case_name=$1
  : >"$MOCK_LOG"
  (cd "$repo" && bash scripts/deploy_kb_bundle.sh) >"$tmp/out" 2>"$tmp/err"
}
has() { grep -qF -- "$2" "$tmp/$1" || fail "$1 lacks: $2"; }
lacks() { ! grep -qF -- "$2" "$tmp/$1" || fail "$1 has: $2"; }

git init --quiet --bare --initial-branch=main "$tmp/origin.git"
publish reviewed-v1
v1=$(sha_of "$release/kb_offline_bundle.tar.gz")
cd "$repo"
git init --quiet --initial-branch=main
git config user.name "KB Test"
git config user.email "kb-test@example.test"
pin "$v1"
git add .env.example scripts
git commit --quiet -m base
git remote add origin "$tmp/origin.git"
git push --quiet origin main
printf 'KB_BUNDLE_SHA256=%s\n' "$v1" >.env

# A refresh republished kb-latest, but its checksum PR is not merged yet.
publish refreshed-v2
v2=$(sha_of "$release/kb_offline_bundle.tar.gz")
cp "$release/kb_offline_bundle.tar.gz" "$tmp/v2.tar.gz"
deploy unmerged_refresh_is_not_installed || fail "exit $?"
has out "KB_ALREADY_CURRENT sha256=$v1"
lacks log curl

git clone --quiet "$tmp/origin.git" "$tmp/maintainer"
git -C "$tmp/maintainer" config user.name "KB Test"
git -C "$tmp/maintainer" config user.email "kb-test@example.test"
merge_pin "$v2"

# The checksum PR merged, but someone replaced kb-latest's bundle and checksum.
publish swapped
if deploy replaced_release_is_skipped; then fail "installed a bundle main does not pin"; fi
has err "kb-latest holds $(sha_of "$release/kb_offline_bundle.tar.gz"), not the KB_BUNDLE_SHA256 merged on main ($v2)"
lacks log 'curl kb_offline_bundle.tar.gz'
grep -qx "KB_BUNDLE_SHA256=$v1" .env || fail ".env changed"

# ...or published the reviewed checksum next to a different bundle.
publish swapped "$v2"
if deploy mismatched_bundle_is_rejected; then fail "installed a bundle main does not pin"; fi
has log 'curl kb_offline_bundle.tar.gz'
lacks log 'volume create'
grep -qx "KB_BUNDLE_SHA256=$v1" .env || fail ".env changed"

cp "$tmp/v2.tar.gz" "$release/kb_offline_bundle.tar.gz"
deploy reviewed_bundle_rolls_out || fail "exit $?"
has out "KB_DEPLOY_OK sha256=$v2 previous=$v1"
grep -qx "KB_BUNDLE_SHA256=$v2" .env || fail ".env lacks the new checksum"
has log "docker volume create metaharmonizer_engine_cache_${v2:0:12}"
has log 'exec -T api python'

# v3 is merged next but breaks in each way below; every time production keeps
# running v2: same .env, same release record, api/worker back on v2's volumes.
publish candidate-v3
v3=$(sha_of "$release/kb_offline_bundle.tar.gz")
merge_pin "$v3"
live_install >"$tmp/live-v2"
on_v2() {
  live_install | cmp -s - "$tmp/live-v2" || fail "production no longer runs v2"
  [[ $(grep '^switched to' "$tmp/log" | tail -1) == "switched to metaharmonizer_engine_cache_${v2:0:12}" ]] ||
    fail "api/worker were not switched back to v2"
}

status=0
MOCK_TERM_ON_SWITCH="$tmp/terminated" deploy terminated_switch_rolls_back || status=$?
[[ $status == 143 ]] || fail "exit $status, want 143"
has log "switched to metaharmonizer_engine_cache_${v3:0:12}"
on_v2
[[ ! -e "$tmp/state/failed.sha256" ]] || fail "an interrupted run marked v3 as failed"

if MOCK_FAIL=probe deploy failed_probe_leaves_production_alone; then fail "installed a bundle that failed its probe"; fi
lacks log 'switched to'
live_install | cmp -s - "$tmp/live-v2" || fail "production no longer runs v2"
grep -qx "$v3" "$tmp/state/failed.sha256" || fail "the failed bundle was not recorded"

# The next hourly run neither downloads it again nor passes silently.
if deploy failed_bundle_is_not_downloaded_again; then fail "succeeded"; fi
has err "already failed validation"
lacks log curl
lacks log docker

if KB_DEPLOY_FORCE=1 MOCK_FAIL=snapshot deploy failed_snapshot_check_rolls_back; then fail "kept v3"; fi
has err 'restoring previous volumes'
has log "switched to metaharmonizer_engine_cache_${v3:0:12}"
on_v2

# The daily cleanup keeps what these rollbacks need, read from the state this
# updater wrote: v2's live set and the set v2 replaced. v3's set may go.
case_name=cleanup_keeps_rollback_volumes
(cd "$repo" && python3 - "$source_root/scripts/production_report.py") >"$tmp/retained" <<'PY'
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("production_report", sys.argv[1])
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)
print("\n".join(sorted(report.retained_kb_volumes())))
PY
for kind in engine_cache corpus_data hf_cache; do
  grep -qx "metaharmonizer_${kind}_${v2:0:12}" "$tmp/retained" || fail "cleanup would delete v2's $kind"
  grep -qx "metaharmonizer_${kind}" "$tmp/retained" || fail "cleanup would delete the $kind v2 replaced"
  lacks retained "metaharmonizer_${kind}_${v3:0:12}"
done

# Once main pins another bundle, it is installed and the failure record cleared.
publish refreshed-v4
v4=$(sha_of "$release/kb_offline_bundle.tar.gz")
merge_pin "$v4"
deploy next_pin_rolls_out || fail "exit $?"
has out "KB_DEPLOY_OK sha256=$v4 previous=$v2"
[[ ! -e "$tmp/state/failed.sha256" ]] || fail "the failure record outlived a successful rollout"

printf 'KB deployment tests passed\n'
