#!/usr/bin/env bash
# A disk that is full: while building, while running.
set -uo pipefail
source scratch/lib.sh
write_env
DIR=$(docker info --format '{{.DockerRootDir}}')
free_mb() { df -Pm "$DIR" | awk 'NR==2 {print $4}'; }
fill() { sudo fallocate -l "$(( $(free_mb) - $1 ))M" /filler.bin; echo "free now: $(free_mb) MB"; }
head_ "1. the image build runs out of space"
fill 1500
docker compose build api > /tmp/build.log 2>&1; echo "=> exit $?"; grep -iE 'no space|failed to solve' /tmp/build.log | cut -c1-220 | sort | uniq -c
sudo rm -f /filler.bin
head_ "2. the disk fills up while the site runs"
site_up
PW=Pw-$(openssl rand -hex 12); account admin@example.org admin "$PW"; T=$(token admin@example.org "$PW")
sh_ 'docker system df'
fill 0; sudo sh -c 'cat /dev/zero > /filler2.bin' 2>/dev/null; echo "free now: $(free_mb) MB"
up() { printf 'sample_id,note\n' > /tmp/t.csv; for i in $(seq 1 "$1"); do echo "$i,$RANDOM$RANDOM$RANDOM$RANDOM$RANDOM"; done >> /tmp/t.csv; curl -sS -m 60 "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/tmp/t.csv -F mode=schema -w ' <HTTP %{http_code}>\n'; }
(mkdir -p /dev/shm/t && export TMPDIR=/dev/shm/t; cd /dev/shm/t; true)
echo "upload:"; python3 - > /dev/shm/t/big.csv <<'EOF'
print("sample_id,note")
for i in range(1500): print(f"{i}," + "x" * 2000)
EOF
curl -sS -m 60 "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/dev/shm/t/big.csv -F mode=schema -w ' <HTTP %{http_code}>\n'
echo "sign-ins:"; for _ in 1 2 3; do login admin@example.org "$PW" | tail -1; done
echo "redis:"; docker compose exec -T redis redis-cli set filltest "$(head -c 6000 /dev/urandom | base64 -w0)"; for i in 1 2 3; do docker compose exec -T redis redis-cli set "fill$i" "$(head -c 6000 /dev/urandom | base64 -w0)"; sleep 1; done
login admin@example.org "$PW" | cut -c1-200; curl -sS $ORIGIN/readyz; echo
docker compose logs --no-log-prefix api 2>/dev/null | grep -oE 'No space left on device|MISCONF[^"\\]*|DiskFull[A-Za-z]*' | sort | uniq -c
docker compose logs --no-log-prefix postgres redis 2>/dev/null | grep -iE 'space|MISCONF|PANIC' | sort -u | tail -5 | cut -c1-250
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
sh_ 'df -h /var/lib/docker'; sh_ 'docker system df'
head_ "3. the clean-up the guide gives"
sh_ 'docker builder prune -f | tail -1'; sh_ 'docker image prune -f | tail -1'; sh_ 'df -h /var/lib/docker'
sleep 3; curl -sS -m 60 "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/dev/shm/t/big.csv -F mode=schema -w ' <HTTP %{http_code}>\n'; login admin@example.org "$PW" | tail -1; curl -sS $ORIGIN/readyz; echo
sudo rm -f /filler.bin /filler2.bin
head_ "4. what the script does"; sh_ 'python3 scripts/production_report.py prune --cap-build-cache'