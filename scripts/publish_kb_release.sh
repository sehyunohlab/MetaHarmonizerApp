#!/usr/bin/env bash
# Publish the KB bundle in DIR, kb_offline_bundle.tar.gz with its checksum in
# kb_offline_bundle.sha256, in parts under GitHub's 2 GiB release-asset limit:
#   1. in a release of its own, kb-<first 12 characters of the checksum>. It is
#      never changed again, so a version of the app can always install the
#      bundle it pins;
#   2. in kb-latest, which always holds the newest bundle. The next refresh
#      builds on it, and deployed tools older than these releases install it.
# RUN_URL is the workflow run that built the bundle. Needs GH_TOKEN.
#
#   scripts/publish_kb_release.sh DIR RUN_URL
set -euo pipefail

usage='usage: publish_kb_release.sh DIR RUN_URL'
dir=${1:?$usage}
run_url=${2:?$usage}
cd "$dir"

sha=$(awk '{print $1}' kb_offline_bundle.sha256)
[[ "$sha" =~ ^[0-9a-f]{64}$ ]] || { echo "No checksum in $dir/kb_offline_bundle.sha256" >&2; exit 1; }
tag="kb-${sha:0:12}"
releases="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:?}/releases"

# CC BY asks for credit wherever the data is published.
notes="The offline knowledge base and embedding models with SHA-256 \`$sha\`, built by [this refresh]($run_url). The release [$tag]($releases/tag/$tag) keeps this bundle for good; \`kb-latest\` always holds the newest one.

## Install

Every version of the app names the bundle it was released with in its \`.env.example\`. To install this one, set both lines in \`.env\`:

\`\`\`
KB_BUNDLE_URL=$releases/download/$tag/kb_offline_bundle.tar.gz
KB_BUNDLE_SHA256=$sha
\`\`\`

Then build the image the import runs in, and import it:

\`\`\`
docker compose build api
docker compose --profile kb run --rm kb-import
\`\`\`

## Attribution and licences

- NCI Thesaurus (NCIt): CC BY 4.0 / U.S. Government work
- UBERON, Cell Ontology (CL), Gene Ontology (GO), MONDO: CC BY
- Experimental Factor Ontology (EFO): Apache 2.0
- SNOMED CT: only the terms the target schemas list, © SNOMED International
- Models all-MiniLM-L6-v2 and SapBERT (cambridgeltl): Apache 2.0"

# GitHub sometimes drops a multi-GB upload. When it replaces an asset, the old
# one is gone by then, so giving up would leave kb-latest without a bundle.
retry() {
  local delay
  for delay in 15 30 60; do
    "$@" && return
    echo "Failed; trying again in ${delay}s: ${*:1:4}" >&2
    sleep "$delay"
  done
  "$@"
}

split -b 1900m -d -a 2 kb_offline_bundle.tar.gz kb_offline_bundle.tar.gz.part
ls kb_offline_bundle.tar.gz.part?? > kb_offline_bundle.tar.gz.parts

retry gh release create "$tag" \
  kb_offline_bundle.tar.gz.part?? kb_offline_bundle.tar.gz.parts kb_offline_bundle.sha256 \
  --latest=false --title "Knowledge base ${sha:0:12}" --notes "$notes"

retry gh release upload kb-latest kb_offline_bundle.tar.gz.part?? --clobber
retry gh release upload kb-latest kb_offline_bundle.tar.gz.parts kb_offline_bundle.sha256 --clobber
# Drop the previous bundle's leftovers: a bundle published whole, and parts
# beyond the new count.
gh release view kb-latest --json assets --jq '.assets[].name' | while read -r name; do
  case "$name" in
    kb_offline_bundle.tar.gz)
      gh release delete-asset kb-latest "$name" --yes ;;
    kb_offline_bundle.tar.gz.part[0-9][0-9])
      grep -qxF "$name" kb_offline_bundle.tar.gz.parts || gh release delete-asset kb-latest "$name" --yes ;;
  esac
done
gh release edit kb-latest --latest=false --notes "$notes"
