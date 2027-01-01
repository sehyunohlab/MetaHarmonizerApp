#!/usr/bin/env bash
# Both fixes as the operator and the person meet them, and sign-in on a full disk.
set -uo pipefail
source scratch/lib.sh
write_env; set_env RATE_LIMIT_ANON 100000
site_up; browser_up
PW=Pw-$(openssl rand -hex 12)
psql_() { docker compose exec -T postgres psql -U mh -d metaharmonizer "$@"; }
account admin@example.org admin "$PW"; account user@example.org curator "$PW"
register two@gmail.example "$PW" >/dev/null
head_ "before"; browser login two@gmail.example "$PW" d-unverified
show docker compose --profile seed run --rm -e SEED_EMAIL=two@gmail.example seed
head_ "after"; browser login two@gmail.example "$PW" d-verified
psql_ -Atc "select email, role, email_verified, approved from users order by id"
head_ "a mistyped address"; show docker compose --profile seed run --rm -e SEED_EMAIL=too@gmail.example seed
head_ "again, already verified"; show docker compose --profile seed run --rm -e SEED_EMAIL=two@gmail.example seed
psql_ -Atc "select count(*) from users"
sleep 61
head_ "Redis stopped"; docker compose stop redis >/dev/null 2>&1; browser login user@example.org "$PW" d-redis-down; login user@example.org "$PW"; login user@example.org wrong
show docker compose ps -a redis
sh_ 'docker compose exec api curl -sS http://localhost:8000/readyz'
sh_ 'docker compose logs --no-log-prefix --since 2m api | grep "Login lockout" | tail -2 | cut -c1-300'
show docker compose up -d redis; sleep 8; browser login user@example.org "$PW" d-redis-back
sleep 61
head_ "a full disk on a running site"; df -h / | tail -1
sudo fallocate -l "$(df -Pm / | awk 'NR==2 {print $4}')M" /fill.bin; for n in 1 2 3; do sudo sh -c "cat /dev/zero > /fill$n.bin" 2>/dev/null; done; df -h / | tail -1
for i in $(seq 1 600); do curl -sS -o /dev/null "$ORIGIN/api/v1/auth/login" -H 'Content-Type: application/json' -d "{\"email\":\"nobody$i@example.org\",\"password\":\"x\"}"; done
browser login user@example.org "$PW" d-disk-full; login user@example.org "$PW"
sh_ 'docker compose exec api curl -sS http://localhost:8000/readyz'
show docker compose ps -a --format 'table {{.Service}}\t{{.Status}}'
sh_ 'docker compose logs --no-log-prefix --since 2m api | grep -iE "space|MISCONF|lockout" | sort | uniq -c | sort -rn | head -5 | cut -c1-400'
sh_ 'docker compose logs --no-log-prefix --since 2m redis | grep -i space | tail -2'
sh_ 'docker compose logs --no-log-prefix --since 2m postgres | grep -i space | tail -3'
sh_ 'df -h /var/lib/docker | tail -1; docker system df'
show python3 scripts/production_report.py prune --cap-build-cache
df -h / | tail -1; sleep 20
show docker compose ps -a --format 'table {{.Service}}\t{{.Status}}'
browser login user@example.org "$PW" d-disk-pruned
sudo rm -f /fill.bin /fill1.bin /fill2.bin /fill3.bin; docker compose up -d >/dev/null 2>&1; docker compose up -d --wait api worker >/dev/null 2>&1; sleep 30
head_ "space is back"; browser login user@example.org "$PW" d-disk-back; curl -sS $ORIGIN/readyz