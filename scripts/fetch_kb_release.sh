#!/usr/bin/env bash
# Download the published KB bundle from the kb-latest release into DEST_DIR as
# kb_offline_bundle.tar.gz, joining its parts when it is published in parts
# (listed in order by kb_offline_bundle.tar.gz.parts), and its checksum as
# kb_offline_bundle.sha256. Needs GH_TOKEN.
#
#   scripts/fetch_kb_release.sh DEST_DIR
set -euo pipefail

dest=${1:?usage: fetch_kb_release.sh DEST_DIR}
mkdir -p "$dest"
# GitHub sometimes resets a multi-GB download part-way, so retry with growing
# waits. Each attempt downloads every asset again; --clobber overwrites what a
# failed attempt left half-written.
attempts=4 delay=10
for ((attempt = 1; ; attempt++)); do
  gh release download kb-latest -p 'kb_offline_bundle.tar.gz*' -p kb_offline_bundle.sha256 \
    -D "$dest" --clobber && break
  ((attempt < attempts)) || { echo "KB download failed after $attempts attempts" >&2; exit 1; }
  echo "KB download failed (attempt $attempt of $attempts); retrying in ${delay}s" >&2
  sleep "$delay"
  delay=$((delay * 2))
done
if [ -f "$dest/kb_offline_bundle.tar.gz.parts" ]; then
  : > "$dest/kb_offline_bundle.tar.gz"
  while read -r part; do
    [ -n "$part" ] || continue
    [[ "$part" =~ ^[A-Za-z0-9._-]+\.part[0-9]{2}$ ]] || { echo "Invalid KB bundle part: $part" >&2; exit 1; }
    cat "$dest/$part" >> "$dest/kb_offline_bundle.tar.gz"
    rm -f "$dest/$part"
  done < "$dest/kb_offline_bundle.tar.gz.parts"
  rm -f "$dest/kb_offline_bundle.tar.gz.parts"
fi
