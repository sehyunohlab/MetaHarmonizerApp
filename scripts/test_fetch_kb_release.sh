#!/usr/bin/env bash
# Run publish_kb_release.sh and fetch_kb_release.sh against stand-ins for
# `gh release` (whose downloads can drop the connection part-way through a part)
# and `sleep` (which returns at once).
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mocks="$tmp/mocks" releases="$tmp/releases" release="$tmp/releases/kb-latest"
mkdir -p "$mocks" "$release"

# gh stand-in: a release is the directory $MOCK_RELEASES/<tag> with its assets,
# and its notes are in <tag>.notes. MOCK_CREATE_FAILS=1 fails `create`. The first
# $MOCK_UPLOAD_DROPS uploads fail after deleting what they were to replace.
# `download` serves the assets that match the -p patterns, and handles files
# already in -D the way gh does (an error unless --clobber overwrites them or
# --skip-existing keeps them). The first $MOCK_DROPS calls fail like a reset
# connection, leaving the first part half-written.
cat >"$mocks/gh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
export LC_ALL=C
printf 'gh %s\n' "$*" >>"${MOCK_LOG:?}"
call=$(grep -c '^gh ' "$MOCK_LOG")
verb=$2 release="${MOCK_RELEASES:?}/$3"
shift 3
files=() patterns=() dir=. existing=refuse notes=
while (($#)); do
  case $1 in
    -p) patterns+=("$2"); shift ;;
    -D) dir=$2; shift ;;
    --notes) notes=$2; shift ;;
    --title | --json | --jq) shift ;;
    --clobber) existing=overwrite ;;
    --skip-existing) existing=keep ;;
    --*) ;;
    *) files+=("$1") ;;
  esac
  shift
done
case $verb in
  create)
    [[ ${MOCK_CREATE_FAILS:-0} != 1 ]] || { echo 'HTTP 502: Server Error' >&2; exit 1; }
    mkdir "$release"
    cp "${files[@]}" "$release/"
    printf '%s\n' "$notes" >"$release.notes"
    exit
    ;;
  upload)
    if (($(grep -c '^gh release upload' "$MOCK_LOG") <= ${MOCK_UPLOAD_DROPS:-0})); then
      (cd "$release" && rm -f "${files[@]}")
      echo 'write tcp 10.1.0.4:48120->140.82.114.6:443: write: connection reset by peer' >&2
      exit 1
    fi
    for file in "${files[@]}"; do
      [[ ! -e $release/$file || $existing == overwrite ]] || { echo "asset under the same name already exists: $file" >&2; exit 1; }
      cp "$file" "$release/"
    done
    exit
    ;;
  view) ls "$release"; exit ;;
  delete-asset) rm "$release/${files[0]}"; exit ;;
  edit) printf '%s\n' "$notes" >"$release.notes"; exit ;;
esac
assets=()
for file in "$release"/*; do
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
    head -c "$(($(wc -c <"$release/$name") / 2))" "$release/$name" >"$dir/$name"
    echo 'read tcp 10.1.0.4:48120->185.199.110.133:443: read: connection reset by peer' >&2
    exit 1
  fi
  cp "$release/$name" "$dir/$name"
done
EOF
cat >"$mocks/sleep" <<'EOF'
#!/usr/bin/env bash
printf 'sleep %s\n' "$*" >>"${MOCK_LOG:?}"
EOF
# Real bundles are published in two or more parts of 1900 MB.
cat >"$mocks/split" <<EOF
#!/usr/bin/env bash
[[ " \$* " == *" 1900m "* ]] || exit 1
exec $(command -v split) "\${@/1900m/5}"
EOF
chmod +x "$mocks"/*
export PATH="$mocks:$PATH" MOCK_RELEASES="$releases" MOCK_LOG="$tmp/log" GITHUB_REPOSITORY=owner/repo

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
publish() {
  case_name=$1
  : >"$MOCK_LOG"
  rm -rf "$tmp/build"
  mkdir "$tmp/build"
  printf 'a new bundle\n' >"$tmp/build/kb_offline_bundle.tar.gz"
  (cd "$tmp/build" && sha256sum kb_offline_bundle.tar.gz >kb_offline_bundle.sha256)
  bash "$source_root/scripts/publish_kb_release.sh" "$tmp/build" https://example.test/run/1 >"$tmp/out" 2>"$tmp/err"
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

# A bundle that can't get its permanent release must not reach kb-latest either.
printf 'a bundle once published whole\n' >"$release/kb_offline_bundle.tar.gz"
cp -R "$release" "$tmp/before"
if MOCK_CREATE_FAILS=1 publish failed_release_leaves_kb_latest_alone; then fail "succeeded"; fi
diff -r "$tmp/before" "$release" || fail "kb-latest changed"

MOCK_UPLOAD_DROPS=1 publish new_bundle_gets_its_own_release || fail "exit $?"
sha=$(awk '{print $1}' "$tmp/build/kb_offline_bundle.sha256")
own="$releases/kb-${sha:0:12}"
[[ $(cd "$own" && echo *) == "kb_offline_bundle.sha256 kb_offline_bundle.tar.gz.part00 kb_offline_bundle.tar.gz.part01 kb_offline_bundle.tar.gz.part02 kb_offline_bundle.tar.gz.parts" ]] ||
  fail "unexpected assets: $(ls "$own")"
cat "$own"/*.part?? | cmp -s - "$tmp/build/kb_offline_bundle.tar.gz" || fail "the release lacks the bundle"
diff -r "$own" "$release" || fail "kb-latest is not a copy of the new bundle alone"
# GitHub must keep showing the app's newest version as the latest release.
grep -q '^gh release create .*--latest=false' "$tmp/log" || fail "the bundle became the latest release"
grep -qF "$sha" "$releases/kb-latest.notes" || fail "kb-latest's notes name another bundle"

fetch published_bundle_is_fetched_back || fail "exit $?"
cmp -s "$tmp/$case_name/kb_offline_bundle.tar.gz" "$tmp/build/kb_offline_bundle.tar.gz" || fail "another bundle came back"

printf 'KB release tests passed\n'
