#!/usr/bin/env bash
# The words people see when they upload.
set -uo pipefail
source scratch/lib.sh
write_env; set_env RATE_LIMIT_ANON 1000
site_up; browser_up
PW=Pw-$(openssl rand -hex 12)
psql_() { docker compose exec -T postgres psql -U mh -d metaharmonizer "$@"; }
account admin@example.org admin "$PW"; account busy@example.org curator "$PW"; account user@example.org curator "$PW"
up() { docker compose up -d --wait api worker >/dev/null 2>&1; }
head_ "normal"; WAIT=25000 browser upload user@example.org "$PW" u-normal
head_ "worker stopped: waiting"; docker compose stop worker >/dev/null 2>&1; browser upload user@example.org "$PW" u-worker-down
head_ "three active"; T=$(token busy@example.org "$PW"); for i in 1 2 3; do printf 'sample_id,sex\n%s,male\n' "$i$RANDOM" > /tmp/t.csv; curl -sS "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/tmp/t.csv -F mode=schema >/dev/null; done; browser upload busy@example.org "$PW" u-three-active
head_ "queue full"; set_env JOB_MAX_QUEUE_DEPTH 2; docker compose up -d --wait --no-deps api >/dev/null 2>&1; browser upload user@example.org "$PW" u-queue-full; sed -i '/^JOB_MAX_QUEUE_DEPTH/d' .env
head_ "quota"; set_env JOB_QUOTA_PER_USER 2; set_env JOB_MAX_ACTIVE_PER_USER 0; docker compose up -d --wait --no-deps api >/dev/null 2>&1; browser upload busy@example.org "$PW" u-quota; sed -i '/^JOB_QUOTA_PER_USER/d;/^JOB_MAX_ACTIVE_PER_USER/d' .env
up; sleep 20
head_ "a job that fails"; set_env JOB_RETRY_DELAY_SEC 1; up; docker compose stop worker >/dev/null 2>&1
(sleep 14; ST=$(psql_ -Atc "select study_id from job_runs order by id desc limit 1"); docker compose exec -T api sh -c "rm -f /app/data/uploads/$ST*"; docker compose up -d worker >/dev/null 2>&1) & WAIT=80000 browser upload user@example.org "$PW" u-job-failed; wait
sh_ "docker compose exec postgres psql -U mh -d metaharmonizer -c \"SELECT id, study_id, attempt, error_code, error_message FROM job_runs WHERE state='failed' ORDER BY id DESC LIMIT 5\""
head_ "already signed in when Redis stops"; (sleep 12; docker compose stop redis >/dev/null 2>&1) & BEFORE_UPLOAD=20000 WAIT=40000 browser upload user@example.org "$PW" u-redis-down; wait; docker compose up -d >/dev/null 2>&1; up
head_ "the knowledge base is missing"; set_env ENGINE_IMPL real; docker compose up -d --no-deps api >/dev/null 2>&1; sleep 90; docker compose ps -a --format 'table {{.Service}}\t{{.Status}}'; MODE_ONTOLOGY=1 browser upload user@example.org "$PW" u-kb-missing