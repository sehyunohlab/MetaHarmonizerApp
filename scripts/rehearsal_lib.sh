#!/usr/bin/env bash
# Functions shared by the steps of .github/workflows/upgrade-rehearsal.yml, which
# sets the variables used here. Sourcing it enters the rehearsed installation.
# shellcheck disable=SC2034  # the steps read what the functions set
set -euo pipefail
cd "$INSTALL"
stable_tool=$HOME/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh

set_value() {
  sed -i "s|^$1=.*|$1=$2|" .env
  grep -q "^$1=" .env || printf '%s=%s\n' "$1" "$2" >> .env
}

site_is_up() {
  curl -fsS --retry 30 --retry-delay 2 --retry-all-errors "$SITE/readyz"
}

# must_fail TEXT COMMAND...: it fails, and says why.
must_fail() {
  local text=$1 output
  shift
  if output=$("$@" 2>&1); then
    printf '%s\n' "$output"
    echo "::error::This had to fail: $*"
    exit 1
  fi
  printf '%s\n' "$output"
  grep -qF -- "$text" <<< "$output" || { echo "::error::It failed for another reason"; exit 1; }
}

# timed NAME COMMAND...: sets $took, and $down for how long the site was away.
timed() {
  local name=$1 probe
  shift
  while :; do
    printf '%s %s\n' "$(date +%s)" "$(curl -s -o /dev/null -m 2 -w '%{http_code}' "$SITE/readyz" || true)"
    sleep 1
  done > "$PRIVATE/$name.probe" &
  probe=$!
  SECONDS=0
  "$@" 2>&1 | tee "$RUNNER_TEMP/report/$name.txt"
  took=$SECONDS
  kill "$probe"
  down=$(awk '$2 != 200 {if (!first) first = $1; last = $1} END {print first ? last - first : 0}' "$PRIVATE/$name.probe")
}

# DEPLOY.md section 8.
install_units() {
  local unit
  for unit in deploy/systemd/*; do
    sed "s|/home/ubuntu/metaHarmonizer|$PWD|g; s|/home/ubuntu|$HOME|g; s|^User=ubuntu$|User=$(id -un)|" "$unit" |
      sudo tee "/etc/systemd/system/${unit##*/}" > /dev/null
  done
  sudo systemctl daemon-reload
}

# Installs the knowledge base of release $1 and sets $took.
update_knowledge_base() {
  local wanted
  wanted=$(git show "$1:.env.example" | sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-f]{64}).*/\1/p')
  SECONDS=0
  sudo systemctl start metaharmonizer-kb-update.service ||
    { sudo journalctl -u metaharmonizer-kb-update.service --no-pager | tail -40; exit 1; }
  took=$SECONDS
  sudo journalctl -u metaharmonizer-kb-update.service --no-pager -o cat | grep -E 'KB_ALREADY_CURRENT|KB_DEPLOY_OK' | tail -1
  grep -q "^KB_BUNDLE_SHA256=$wanted" .env
  site_is_up
}

installed_knowledge_base() {
  sed -n 's/^KB_BUNDLE_SHA256=//p' .env | cut -c1-12
}

snapshot() {
  python3 "$DATA" stored "$PRIVATE/$1.json"
}
hash_exports() {
  python3 "$DATA" exports --url "$SITE" --accounts "$ACCOUNTS" "$PRIVATE/$1-exports.json"
}
# compare_all BEFORE AFTER [OPTION...]: rows and files, then exports.
compare_all() {
  local failed=0
  python3 "$DATA" compare "$PRIVATE/$1.json" "$PRIVATE/$2.json" "${@:3}" || failed=1
  echo
  python3 "$DATA" compare "$PRIVATE/$1-exports.json" "$PRIVATE/$2-exports.json" || failed=1
  return "$failed"
}
