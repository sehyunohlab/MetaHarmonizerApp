#!/usr/bin/env bash
# The hourly knowledge-base update: every way it ends without a new bundle.
set -uo pipefail
source scratch/lib.sh
write_env; set_env ENGINE_IMPL metaharmonizer
docker compose build --quiet api web >/dev/null 2>&1
kbq() { quiet | grep -vE ' - INFO - |OntoMap|FAISSSQLite|Batches|ConceptTable|SynonymDict|NCIDb'; }
GOOD=$(sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-f]{64}).*/\1/p' .env.example)
mkdir -p /tmp/mirror && cd /tmp/mirror
B=https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-${GOOD:0:12}
curl -fsSL --retry 5 "$B/kb_offline_bundle.tar.gz.parts" -o parts && while read -r p; do curl -fsSL --retry 5 "$B/$p" >> kb_offline_bundle.tar.gz; done < parts
echo "$GOOD  kb_offline_bundle.tar.gz" | sha256sum -c -
cd "$OLDPWD"; sudo mkdir -p kb && sudo ln "/tmp/mirror/kb_offline_bundle.tar.gz" kb/kb_offline_bundle.tar.gz 2>/dev/null || sudo cp /tmp/mirror/kb_offline_bundle.tar.gz kb/
docker compose --profile kb run --rm kb-import 2>&1 | kbq | tail -2; sudo rm -f kb/kb_offline_bundle.tar.gz
docker compose up -d --wait api worker 2>&1 | tail -2
# A second valid bundle with another checksum: gzip allows trailing zero bytes.
mkdir -p /tmp/next && cp /tmp/mirror/kb_offline_bundle.tar.gz /tmp/next/ && printf '\0\0\0\0' >> /tmp/next/kb_offline_bundle.tar.gz
NEXT=$(sha256sum /tmp/next/kb_offline_bundle.tar.gz | cut -d' ' -f1); echo "$NEXT  kb_offline_bundle.tar.gz" > /tmp/next/kb_offline_bundle.sha256
(cd /tmp/next && python3 -m http.server 9001 >/tmp/next.log 2>&1 &)
# A stand-in for the project's repository, so that the test controls its main.
git config user.email test@example.org; git config user.name test
rm -rf /tmp/up.git /tmp/up; git clone --quiet --bare . /tmp/up.git; git clone --quiet /tmp/up.git /tmp/up; (cd /tmp/up && git config user.email t@example.org && git config user.name t && git checkout -q -B main)
pin() { (cd /tmp/up && sed -i -E "s/^KB_BUNDLE_SHA256=[0-9a-f]{64}/KB_BUNDLE_SHA256=$1/" .env.example && git commit -qam "pin $2" --allow-empty && git push -q -f origin HEAD:main); }
pin "$GOOD" good; git remote set-url origin /tmp/up.git
sudo cp deploy/systemd/metaharmonizer-kb-update.* /etc/systemd/system/
echo "--- installed exactly as shipped"; sudo systemctl daemon-reload; show sudo systemctl start metaharmonizer-kb-update.service
sh_ 'journalctl -u metaharmonizer-kb-update.service -n 4 --no-pager'
sudo sed -i "s|/home/ubuntu/metaHarmonizer|$PWD|g; s|/home/ubuntu|$HOME|g; s|^User=.*|User=$USER|" /etc/systemd/system/metaharmonizer-kb-update.service; sudo systemctl daemon-reload
up() { sudo systemctl start metaharmonizer-kb-update.service; echo "=> exit $?"; journalctl -u metaharmonizer-kb-update.service --since "${1:-20 sec ago}" --no-pager -o cat | kbq | tail -"${2:-5}" | cut -c1-500; systemctl show metaharmonizer-kb-update.service -p Result --value; }
head_ "1. nothing new"; up
head_ "2. main pins a bundle that has no release"; pin "$(printf 'a%.0s' $(seq 1 64))" missing; up "60 sec ago"
head_ "3. the silent case: origin is a copy that no longer follows the project"
git clone --quiet --bare /tmp/up.git /tmp/fork.git; (cd /tmp/fork.git && git update-ref refs/heads/main "$(git rev-parse main~1)")
pin "$NEXT" next
git remote set-url origin /tmp/fork.git; up; sh_ 'git remote get-url origin'
git remote set-url origin /tmp/up.git
head_ "4. a release deployment stays at its own bundle"
mkdir -p ~/.local/state/metaharmonizer/deploy; git tag -f v9.9.9 "$(git rev-parse HEAD)" >/dev/null; printf 'release=v9.9.9\n' > ~/.local/state/metaharmonizer/deploy/current.env; up; rm ~/.local/state/metaharmonizer/deploy/current.env; git tag -d v9.9.9 >/dev/null
head_ "5. the bundle arrives, but its first installation fails: full disk"
sudo sed -i "/^Environment=KB_DEPLOY_REPO_ROOT/a Environment=KB_DEPLOY_BUNDLE_URL=http://localhost:9001/kb_offline_bundle.tar.gz" /etc/systemd/system/metaharmonizer-kb-update.service; sudo systemctl daemon-reload
FREE=$(df -Pm / | awk 'NR==2 {print $4}'); sudo fallocate -l "$((FREE-7000))M" /filler.bin; df -h / | tail -1
up "15 min ago" 12; cat ~/.local/state/metaharmonizer/kb-deploy/failed.sha256; sudo rm -f /filler.bin
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'; grep '^KB_BUNDLE_SHA256=' .env
head_ "6. the next hour"; up
sh_ 'ls -l ~/.local/state/metaharmonizer/kb-deploy/'
head_ "7. the retry"
( KB_DEPLOY_FORCE=1 KB_DEPLOY_BUNDLE_URL=http://localhost:9001/kb_offline_bundle.tar.gz ./scripts/deploy_kb_bundle.sh 2>&1; echo "=> exit $?" ) | kbq | tail -4
grep -E '^(KB_BUNDLE|ENGINE_CACHE|CORPUS|HF_CACHE)' .env; up
docker compose exec -T api curl -sS http://localhost:8000/readyz; echo; ls ~/.local/state/metaharmonizer/kb-deploy/
head_ "8. another deployment holds the lock"
( flock 9; sleep 20 ) 9>/tmp/metaharmonizer-deploy.lock & sleep 1; up; wait