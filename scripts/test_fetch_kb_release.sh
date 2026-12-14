#!/usr/bin/env bash
# Run fetch_kb_release.sh against stand-ins for `gh release download` (which can
# drop the connection part-way through a part) and `sleep` (which returns at once).
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mocks="$tmp/mocks" release="$tmp/release"
mkdir -p "$mocks" "$release"

# gh stand-in: serves the kb-latest assets in $MOCK_RELEASE that match the -p
# patterns, and handles files already in -D the way gh does (an error unless
# --clobber overwrites them or --skip-existing keeps them). The first $MOCK_DROPS
# calls fail like a reset connection, leaving the first part half-written.
cat >"$mocks/gh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
export LC_ALL=C
printf 'gh %s\n' "$*" >>"${MOCK_LOG:?}"
call=$(grep -c '^gh ' "$MOCK_LOG")
patterns=() dir=. existing=refuse
while (($#)); do
  case $1 in
    -p) patterns+=("$2"); shift ;;
    -D) dir=$2; shift ;;
    --clobber) existing=overwrite ;;
    --skip-existing) existing=keep ;;
  esac
  shift
done
assets=()
for file in "${MOCK_RELEASE:?}"/*; do
  for pattern in "${patterns[@]}"; do
    if [[ ${file##*/} == $pattern ]]; then assets+=("${file##*/}"); break; fi
  done
done
for name in "${assets[@]}"; do
  if [[ -e $dir/$name && $existing == refuse ]]; then
    echo "$name already exists (use --clobber to overwrite file or --skip-existing to skip file)" >&2
    exit 1
  fi
done
for name in "${assets[@]}"; do
  [[ -e $dir/$name && $existing == keep ]] && continue
  if ((call <= ${MOCK_DROPS:-0})) && [[ $name == *.part[0-9][0-9] ]]; then
    head -c "$(($(wc -c <"$MOCK_RELEASE/$name") / 2))" "$MOCK_RELEASE/$name" >"$dir/$name"
    echo 'read tcp 10.1.0.4:48120->185.199.110.133:443: read: connection reset by peer' >&2
    exit 1
  fi
  cp "$MOCK_RELEASE/$name" "$dir/$name"
done
EOF
cat >"$mocks/sleep" <<'EOF'
#!/usr/bin/env bash
printf 'sleep %s\n' "$*" >>"${MOCK_LOG:?}"
EOF
chmod +x "$mocks"/*
export PATH="$mocks:$PATH" MOCK_RELEASE="$release" MOCK_LOG="$tmp/log"

# kb-latest as published: the bundle in two parts, their order, and its checksum.
printf 'first half of the bundle\n' >"$release/kb_offline_bundle.tar.gz.part00"
printf 'second half of the bundle\n' >"$release/kb_offline_bundle.tar.gz.part01"
printf 'kb_offline_bundle.tar.gz.part00\nkb_offline_bundle.tar.gz.part01\n' >"$release/kb_offline_bundle.tar.gz.parts"
cat "$release/kb_offline_bundle.tar.gz.part00" "$release/kb_offline_bundle.tar.gz.part01" >"$tmp/expected.tar.gz"
(cd "$tmp" && sha256sum expected.tar.gz | sed 's/expected/kb_offline_bundle/') >"$release/kb_offline_bundle.sha256"

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  for file in log out err; do printf -- '--- %s\n' "$file" >&2; cat "$tmp/$file" >&2 || true; done
  exit 1
}
fetch() {
  case_name=$1
  : >"$MOCK_LOG"
  bash "$source_root/scripts/fetch_kb_release.sh" "$tmp/$1" >"$tmp/out" 2>"$tmp/err"
}

MOCK_DROPS=1 fetch dropped_download_is_retried || fail "exit $?"
cmp -s "$tmp/$case_name/kb_offline_bundle.tar.gz" "$tmp/expected.tar.gz" ||
  fail "the bundle is not part00 + part01 in order"
cmp -s "$tmp/$case_name/kb_offline_bundle.sha256" "$release/kb_offline_bundle.sha256" ||
  fail "the checksum was not downloaded"
[[ $(cd "$tmp/$case_name" && ls) == $'kb_offline_bundle.sha256\nkb_offline_bundle.tar.gz' ]] ||
  fail "parts left behind: $(ls "$tmp/$case_name")"
[[ $(grep -c '^gh ' "$tmp/log") == 2 ]] || fail "want one retry"
[[ $(grep '^sleep ' "$tmp/log") == 'sleep 10' ]] || fail "want a 10 s wait before the retry"

if MOCK_DROPS=99 fetch persistent_failure_fails; then fail "succeeded"; fi
[[ $(grep -c '^gh ' "$tmp/log") == 4 ]] || fail "want 4 attempts"
[[ $(grep '^sleep ' "$tmp/log" | tr '\n' ' ') == 'sleep 10 sleep 20 sleep 40 ' ]] ||
  fail "want waits of 10, 20 and 40 s"
grep -qF 'KB download failed after 4 attempts' "$tmp/err" || fail "no final error message"

printf 'KB fetch tests passed\n'
