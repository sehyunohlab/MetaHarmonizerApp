#!/usr/bin/env bash
# Queue limits, a worker that is down, failed jobs, and what the check says.
set -uo pipefail
source scratch/lib.sh
write_env
site_up
PW=Pw-$(openssl rand -hex 12)
account admin@example.org admin "$PW"; for u in a b c; do account $u@example.org curator "$PW"; done
TA=$(token a@example.org "$PW"); TB=$(token b@example.org "$PW"); TC=$(token c@example.org "$PW")
table() { printf 'sample_id,sex\n%s,male\n' "$RANDOM$RANDOM" > /tmp/t.csv; }
submit() { table; curl -sS -m 90 "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $1" -F file=@/tmp/t.csv -F mode="${2:-schema}" -w '\n<HTTP %{http_code}> retry-after=%header{retry-after}\n'; }
check() { python3 scripts/production_report.py check; echo "=> exit $?"; }
psql_() { docker compose exec -T postgres psql -U mh -d metaharmonizer "$@"; }
head_ "0. a normal run"
submit "$TA"; sleep 5
psql_ -c "select id,state,attempt,error_code,left(error_message,80) m from job_runs order by id"
head_ "1. the worker is stopped"
docker compose stop worker >/dev/null 2>&1
submit "$TA"; submit "$TA"; submit "$TA"
echo "a fourth:"; submit "$TA"
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
sh_ 'docker compose exec -T redis redis-cli ZCARD arq:queue'
check
ST=$(psql_ -Atc "select study_id from job_runs order by id desc limit 1"); curl -sS "$ORIGIN/api/v1/jobs/$ST" -H "Authorization: Bearer $TA"; echo
sh_ 'docker compose up -d --wait worker'; sleep 6
sh_ 'docker compose exec -T redis redis-cli ZCARD arq:queue'
psql_ -c "select state,count(*) from job_runs group by 1"
head_ "2. the queue is full"
set_env JOB_MAX_QUEUE_DEPTH 2; docker compose up -d --wait api worker >/dev/null 2>&1; docker compose stop worker >/dev/null 2>&1
submit "$TA"; submit "$TB"; echo "one more:"; submit "$TC"
docker compose up -d --wait worker >/dev/null 2>&1; sleep 6; echo "after the worker is back:"; submit "$TC"
sed -i '/^JOB_MAX_QUEUE_DEPTH/d' .env; docker compose up -d --wait api worker >/dev/null 2>&1
head_ "3. the daily quota"
set_env JOB_QUOTA_PER_USER 2; docker compose up -d --wait api >/dev/null 2>&1
submit "$TB"; submit "$TB"; submit "$TB"
sed -i '/^JOB_QUOTA_PER_USER/d' .env; docker compose up -d --wait api >/dev/null 2>&1
head_ "4. Redis is down while someone uploads"
docker compose stop redis >/dev/null 2>&1
time submit "$TC"
docker compose logs --no-log-prefix --since 1m api | grep 'Could not start' | cut -c1-300
docker compose up -d --wait >/dev/null 2>&1; sleep 5; submit "$TC"
head_ "5. the worker dies during a job"
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' worker
docker compose exec -T worker sh -c 'kill -9 1' ; docker kill -s KILL "$(docker compose ps -q worker)"; sleep 5
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' worker
docker compose up -d --wait worker >/dev/null 2>&1
head_ "6. a job that fails for good, and what the check says afterwards"
# A file removed from storage makes every attempt fail, as a lost volume would.
set_env JOB_RETRY_DELAY_SEC 1; docker compose up -d --wait api worker >/dev/null 2>&1
docker compose stop worker >/dev/null 2>&1; submit "$TA"
ST=$(psql_ -Atc "select study_id from job_runs order by id desc limit 1"); docker compose exec -T api sh -c "rm -f /app/data/uploads/$ST*"
docker compose up -d --wait worker >/dev/null 2>&1; sleep 25
curl -sS "$ORIGIN/api/v1/jobs/$ST" -H "Authorization: Bearer $TA"; echo
psql_ -c "select id,study_id,state,attempt,error_code,left(error_message,120) m from job_runs where state='failed'"
psql_ -c "select id,study_id,error_code,resolved_at,left(error_message,80) m from job_failures"
sh_ "docker compose logs --no-log-prefix worker | grep -E 'harmonize job [0-9]+ failed' | cut -c1-400 | tail -3"
check
echo "--- the owner deletes the study and runs another one successfully"
curl -sS -X DELETE "$ORIGIN/api/v1/studies/$ST" -H "Authorization: Bearer $TA" -w '<HTTP %{http_code}>\n'; submit "$TA"; sleep 6
check
echo "--- a day later: the failed run is outside the 24 h window"
psql_ -qc "update job_runs set created_at = created_at - interval '3 days' where state='failed'; update job_failures set created_at = created_at - interval '3 days'"
check
echo "--- marking it as handled by hand"
psql_ -c "update job_failures set resolved_at = now() where resolved_at is null"
check