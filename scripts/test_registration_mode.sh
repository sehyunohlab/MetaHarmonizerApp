#!/usr/bin/env bash
# Run registration_mode.sh against stand-ins for `docker compose` (whose API runs
# with what the environment file says) and `curl`.
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$source_root"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/mocks"
export MOCK_LOG="$tmp/log" REGISTRATION_ENV_FILE="$tmp/.env" PATH="$tmp/mocks:$PATH"

cat >"$tmp/mocks/docker" <<'EOF'
#!/usr/bin/env bash
printf 'docker %s\n' "$*" >>"$MOCK_LOG"
if [[ " $* " == *" exec -T api "* ]]; then
  printf %s "$(sed -nE 's/^ALLOWED_EMAIL_DOMAINS=([^ ]*).*/\1/p' "$REGISTRATION_ENV_FILE" | tail -1)"
fi
EOF
cat >"$tmp/mocks/curl" <<'EOF'
#!/usr/bin/env bash
printf 'curl %s\n' "$*" >>"$MOCK_LOG"
exit "${MOCK_CURL_EXIT:-0}"
EOF
chmod +x "$tmp/mocks"/*

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  for file in log out .env; do printf -- '--- %s\n' "$file" >&2; cat "$tmp/$file" >&2; done
  exit 1
}
# registration CASE ENV_LINES ARGS...: run the script on an environment file.
registration() {
  case_name=$1
  printf '%s\n' "$2" >"$tmp/.env"
  cp "$tmp/.env" "$tmp/before"
  : >"$MOCK_LOG"
  bash scripts/registration_mode.sh "${@:3}" >"$tmp/out" 2>&1
}
refused_untouched() {
  [[ ! -s "$MOCK_LOG" ]] || fail "docker or curl was called"
  cmp -s "$tmp/.env" "$tmp/before" || fail "the environment file changed"
  grep -qF "$1" "$tmp/out" || fail "the message does not name $1"
}

files='COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml'
address="$files"$'\nAPP_BASE_URL=https://harmonize.example.org/     # public address'

for domains in '*' 'example.org,*' '*.example.org'; do
  if registration "production_refuses_$domains" "$address" open --domains "$domains"; then fail "succeeded"; fi
  refused_untouched DEPLOYMENT_PROFILE
done

registration demo_accepts_a_wildcard "$address"$'\nDEPLOYMENT_PROFILE=demo   # public' open --domains '*' ||
  fail "exit $?"
grep -qxF 'ALLOWED_EMAIL_DOMAINS=*' "$tmp/.env" || fail "the wildcard was not set"

registration checks_its_own_address "$address" open --domains example.org || fail "exit $?"
grep -qxF 'curl -fsS -o /dev/null https://harmonize.example.org/healthz' "$MOCK_LOG" ||
  fail "checked another address"
grep -qxF 'docker compose up -d --no-deps --wait api' "$MOCK_LOG" || fail "named its own Compose files"

if registration unknown_address_changes_nothing "$files" open --domains example.org; then fail "succeeded"; fi
refused_untouched APP_BASE_URL

if registration no_compose_files_changes_nothing "${address#*$'\n'}" close; then fail "succeeded"; fi
refused_untouched COMPOSE_FILE

if MOCK_CURL_EXIT=22 registration failed_check_restores "$address"$'\nALLOWED_EMAIL_DOMAINS=old.org' close; then
  fail "succeeded"
fi
cmp -s "$tmp/.env" "$tmp/before" || fail "the previous setting was not restored"

registration status_ignores_an_inline_comment "$files"$'\nALLOWED_EMAIL_DOMAINS=example.org   # ours' status || fail "exit $?"
grep -qxF 'Registration is open to: example.org' "$tmp/out" || fail "wrong status"
if grep -q WARNING "$tmp/out"; then fail "the running API matches the file"; fi

printf 'registration mode tests passed\n'
