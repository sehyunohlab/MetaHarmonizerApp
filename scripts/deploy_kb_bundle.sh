#!/usr/bin/env bash
set -Eeuo pipefail

repo_root=${KB_DEPLOY_REPO_ROOT:-$(git rev-parse --show-toplevel)}
cd "$repo_root"

# Compose reads the list of its files from .env. Without one it would load
# docker-compose.override.yml, the development override.
grep -q '^COMPOSE_FILE=.' .env 2>/dev/null ||
  { echo "Set COMPOSE_FILE in $repo_root/.env first (DEPLOY.md section 2)." >&2; exit 1; }
compose=(docker compose)
deploy_state=${DEPLOY_STATE_DIR:-${HOME}/.local/state/metaharmonizer/deploy}/current.env
state_dir=${KB_DEPLOY_STATE_DIR:-${HOME}/.local/state/metaharmonizer/kb-deploy}
failed_marker="$state_dir/failed.sha256"
lock_file=${KB_DEPLOY_LOCK_FILE:-/tmp/metaharmonizer-deploy.lock}
keep_releases=${KB_DEPLOY_KEEP_RELEASES:-2}

mkdir -p "$state_dir"
exec 9>"$lock_file"
flock -n 9 || { echo "Another KB deployment is active; exiting."; exit 0; }

tmp=$(mktemp -d)
cleanup() { rm -rf "$tmp"; }
trap cleanup EXIT

# A deployment of a release keeps the bundle that release was tested with, until
# it is upgraded. Any other follows main. deploy_revision.sh records which.
if [[ -f "$deploy_state" ]]; then
  pin_ref=$(sed -n 's/^release=//p' "$deploy_state" | tail -1)
else
  pin_ref=$(git describe --tags --exact-match --match 'v[0-9]*' 2>/dev/null || true)
fi
if [[ -n "$pin_ref" ]]; then
  pinned_by="pinned by release $pin_ref"
else
  pin_ref=origin/main
  # A fork or an old address here would look healthy and never get an update.
  # The address can hold a token before the @.
  pinned_by="pinned by main of $(git remote get-url origin | sed -E 's|//[^/@]*@|//|')"
  git fetch --quiet origin main
fi
# Install only a checksum reviewed and merged on main: whoever can replace a
# release's assets also controls the checksum published next to them.
target_sha=$(git show "$pin_ref:.env.example" | sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-fA-F]{64}).*/\1/p' | tail -1)
[[ "$target_sha" =~ ^[0-9a-fA-F]{64}$ ]] || { echo "No valid KB_BUNDLE_SHA256 in $pin_ref:.env.example." >&2; exit 1; }
target_sha=${target_sha,,}
short_sha=${target_sha:0:12}
# Every bundle has its own release, named after its checksum
# (scripts/publish_kb_release.sh), so the pin also says where to download it.
bundle_url=${KB_DEPLOY_BUNDLE_URL:-https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-$short_sha/kb_offline_bundle.tar.gz}
checksum_url=${KB_DEPLOY_CHECKSUM_URL:-${bundle_url%/*}/kb_offline_bundle.sha256}

current_sha=$(sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-fA-F]{64}).*/\1/p' .env | tail -1 | tr 'A-F' 'a-f')
if [[ "$current_sha" == "$target_sha" && "${KB_DEPLOY_FORCE:-0}" != "1" ]]; then
  echo "KB_ALREADY_CURRENT sha256=$target_sha, $pinned_by"
  exit 0
fi
if [[ -f "$failed_marker" && "$(<"$failed_marker")" == "$target_sha" && "${KB_DEPLOY_FORCE:-0}" != "1" ]]; then
  echo "KB bundle $target_sha already failed validation; it is not downloaded again until $pin_ref pins another one (KB_DEPLOY_FORCE=1 retries it)." >&2
  exit 1
fi
# Skip the large download when the bundle isn't there, or is another one.
if ! curl -fsSL --retry 5 --retry-delay 2 "$checksum_url" -o "$tmp/bundle.sha256"; then
  echo "The KB bundle $pin_ref pins ($target_sha) is not available at ${bundle_url%/*}; nothing changed." >&2
  exit 1
fi
published_sha=$(awk 'NF {print tolower($1); exit}' "$tmp/bundle.sha256")
if [[ "$published_sha" != "$target_sha" ]]; then
  echo "${bundle_url%/*} holds ${published_sha:-no checksum}, not the KB_BUNDLE_SHA256 of $pin_ref ($target_sha); nothing changed." >&2
  exit 1
fi
if [[ "${KB_DEPLOY_DRY_RUN:-0}" == "1" ]]; then
  echo "KB_UPDATE_AVAILABLE current=${current_sha:-none} target=$target_sha, $pinned_by"
  exit 0
fi

bundle="$tmp/kb_offline_bundle.tar.gz"
# A bundle over GitHub's 2 GiB release-asset limit is published in parts,
# listed in order by <bundle>.parts; the sha256 is the whole bundle's.
if curl -fsSL --retry 5 --retry-delay 2 "$bundle_url.parts" -o "$tmp/bundle.parts" 2>/dev/null; then
  : > "$bundle"
  while read -r part; do
    [[ -n "$part" ]] || continue
    [[ "$part" =~ ^[A-Za-z0-9._-]+\.part[0-9]{2}$ ]] || { echo "Invalid KB bundle part: $part" >&2; exit 1; }
    curl -fsSL --retry 5 --retry-delay 2 "${bundle_url%/*}/$part" -o "$tmp/part"
    cat "$tmp/part" >> "$bundle"
    rm -f "$tmp/part"
  done < "$tmp/bundle.parts"
else
  curl -fsSL --retry 5 --retry-delay 2 "$bundle_url" -o "$bundle"
fi
printf '%s  %s\n' "$target_sha" "$bundle" | sha256sum -c -

new_engine="metaharmonizer_engine_cache_${short_sha}"
new_corpus="metaharmonizer_corpus_data_${short_sha}"
new_hf="metaharmonizer_hf_cache_${short_sha}"
for volume in "$new_engine" "$new_corpus" "$new_hf"; do docker volume create "$volume" >/dev/null; done

stage_env="$tmp/stage.env"
cp .env "$stage_env"
write_deploy_env() {
  local file=$1 sha=$2 engine=$3 corpus=$4 hf=$5 replacement
  replacement=$(mktemp "$(dirname "$file")/.env.XXXXXX")
  # Unlike sed, awk ends a last line without a newline, so what follows is not
  # appended to its value.
  awk '!/^(KB_BUNDLE_URL|KB_BUNDLE_SHA256|ENGINE_CACHE_VOLUME|CORPUS_DATA_VOLUME|HF_CACHE_VOLUME)=/' "$file" > "$replacement"
  printf 'KB_BUNDLE_URL=%s\nKB_BUNDLE_SHA256=%s\nENGINE_CACHE_VOLUME=%s\nCORPUS_DATA_VOLUME=%s\nHF_CACHE_VOLUME=%s\n' \
    "$bundle_url" "$sha" "$engine" "$corpus" "$hf" >> "$replacement"
  chmod 600 "$replacement"
  mv "$replacement" "$file"
}
restore_env() {
  local source=$1 destination=$2 replacement
  replacement=$(mktemp "$(dirname "$destination")/.env.XXXXXX")
  cp "$source" "$replacement"
  chmod 600 "$replacement"
  mv "$replacement" "$destination"
}
mark_failed() { printf '%s\n' "$target_sha" > "$failed_marker"; }
# Run a step of the import. Only a bundle that the import's own checks reject is
# recorded as failed: a full disk or a lost connection says nothing about it, and
# trying again does not touch the running site.
import_step() {
  local code=0
  "$@" 2>&1 | tee "$tmp/import.log" || code=$?
  [[ "$code" != 0 ]] || return 0
  if grep -qE '^\[(seed|kb-probe)\] ERROR: ' "$tmp/import.log"; then
    mark_failed
    echo "KB bundle $target_sha failed validation; nothing changed." >&2
  else
    echo "The import of KB bundle $target_sha did not finish; nothing changed, and the next run tries it again." >&2
  fi
  exit "$code"
}
write_deploy_env "$stage_env" "$target_sha" "$new_engine" "$new_corpus" "$new_hf"

stage_compose=(docker compose --env-file "$stage_env")
# KB_ARCHIVE makes the import ignore a bundle left in ./kb. Compose puts it into
# the container's command, so it has to be set for Compose, not with -e.
import_step env KB_ARCHIVE=__staged_candidate_only__ "${stage_compose[@]}" --profile kb run --rm \
  -v "$bundle:/tmp/kb_offline_bundle.tar.gz:ro" \
  -e KB_BUNDLE_URL= \
  kb-import

import_step "${stage_compose[@]}" run --rm --no-deps \
  -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
  api python -m scripts.kb_probe

old_engine=$(sed -nE 's/^ENGINE_CACHE_VOLUME=(.+)$/\1/p' .env | tail -1)
old_corpus=$(sed -nE 's/^CORPUS_DATA_VOLUME=(.+)$/\1/p' .env | tail -1)
old_hf=$(sed -nE 's/^HF_CACHE_VOLUME=(.+)$/\1/p' .env | tail -1)
old_engine=${old_engine:-metaharmonizer_engine_cache}
old_corpus=${old_corpus:-metaharmonizer_corpus_data}
old_hf=${old_hf:-metaharmonizer_hf_cache}
cp .env "$tmp/original.env"

rollback() {
  local code=$1
  trap - ERR
  trap '' INT TERM HUP
  if [[ ${2:-} == failed ]]; then mark_failed; fi
  echo "KB deployment failed; restoring previous volumes." >&2
  restore_env "$tmp/original.env" .env
  "${compose[@]}" up -d --no-deps --force-recreate api worker || true
  exit "$code"
}
# Failures and interruptions alike switch back. Any failure from here on records
# the bundle as failed, because trying it again every hour would take the site
# down every hour.
trap 'rollback "$?" failed' ERR
trap 'rollback 130' INT
trap 'rollback 143' TERM
trap 'rollback 129' HUP

write_deploy_env .env "$target_sha" "$new_engine" "$new_corpus" "$new_hf"
"${compose[@]}" up -d --no-deps --force-recreate api worker

for _ in $(seq 1 90); do
  api_id=$("${compose[@]}" ps -q api)
  worker_id=$("${compose[@]}" ps -q worker)
  api_health=$(docker inspect -f '{{.State.Health.Status}}' "$api_id" 2>/dev/null || true)
  worker_health=$(docker inspect -f '{{.State.Health.Status}}' "$worker_id" 2>/dev/null || true)
  [[ "$api_health" == healthy && "$worker_health" == healthy ]] && break
  sleep 2
done
[[ "$api_health" == healthy && "$worker_health" == healthy ]]
"${compose[@]}" exec -T api curl -fsS http://localhost:8000/healthz >/dev/null

# Through the API's own database connection: the bundled postgres service does
# not run when EXTERNAL_DATABASE_URL points at a managed database.
snapshot_source=$("${compose[@]}" exec -T api python -c '
import asyncio
from app.db.session import SessionLocal
from app.repositories.ontology_snapshots import get_current

async def current_source():
    async with SessionLocal() as db:
        snapshot = await get_current(db)
    return (snapshot and snapshot.source) or ""

print(asyncio.run(current_source()))')
[[ "$snapshot_source" == "$target_sha" ]] || {
  echo "Current ontology snapshot does not match deployed bundle: $snapshot_source" >&2
  false
}

trap - ERR
trap '' INT TERM HUP
rm -f "$failed_marker"
printf '%s\n' "$target_sha" > "$state_dir/current.sha256"
printf '%s\n' "$old_engine" "$old_corpus" "$old_hf" > "$state_dir/previous-volumes"
history="$state_dir/releases"
{
  printf '%s\n' "$short_sha"
  if [[ -f "$history" ]]; then
    cat "$history"
  fi
} | awk 'NF && !seen[$0]++' | head -n "$keep_releases" > "$history.tmp"
mv "$history.tmp" "$history"

mapfile -t release_shas < <(docker volume ls --format '{{.Name}}' \
  | sed -nE 's/^metaharmonizer_engine_cache_([0-9a-f]{12})$/\1/p' \
  | sort -u || true)
if (( ${#release_shas[@]} > keep_releases )); then
  for sha in "${release_shas[@]}"; do
    grep -qxF "$sha" "$history" && continue
    docker volume rm \
      "metaharmonizer_engine_cache_${sha}" \
      "metaharmonizer_corpus_data_${sha}" \
      "metaharmonizer_hf_cache_${sha}" >/dev/null 2>&1 || true
  done
fi

echo "KB_DEPLOY_OK sha256=$target_sha previous=${current_sha:-none}, $pinned_by"
