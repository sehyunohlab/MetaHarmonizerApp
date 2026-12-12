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
cat >"$mocks/docker" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'docker %s\n' "$*" >>"${MOCK_LOG:?}"
case " $* " in
  *" ps -q api "*) echo api-container ;;
  *" ps -q worker "*) echo worker-container ;;
  *" inspect "*) echo healthy ;;
  *" exec -T postgres "*) echo 'service "postgres" is not running' >&2; exit 1 ;;
  *" exec -T api python "*) sed -n 's/^KB_BUNDLE_SHA256=//p' .env | tail -1 ;;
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
(
  cd "$tmp/maintainer"
  git config user.name "KB Test"
  git config user.email "kb-test@example.test"
  pin "$v2"
  git commit --quiet -am "chore(kb): bump KB_BUNDLE_SHA256 after KB refresh"
  git push --quiet origin main
)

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

printf 'KB deployment tests passed\n'
