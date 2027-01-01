#!/usr/bin/env bash
# The exact words people see in the browser.
set -uo pipefail
source scratch/lib.sh
write_env; set_env ALLOWED_EMAIL_DOMAINS example.org
site_up; browser_up
PW=Pw-$(openssl rand -hex 12)
psql_() { docker compose exec -T postgres psql -U mh -d metaharmonizer "$@"; }
head_ "no administrator yet"; browser register first@example.org "$PW" no-admin
account admin@example.org admin "$PW"; account busy@example.org curator "$PW"; account user@example.org curator "$PW"
head_ "unverified"; browser register one@example.org "$PW" registered; browser login one@example.org "$PW" unverified
head_ "pending"; browser register two@gmail.example "$PW" registered-other-domain
psql_ -qc "update users set email_verified=true where email='two@gmail.example'"; browser login two@gmail.example "$PW" pending
sleep 60
head_ "locked"; for _ in 1 2 3 4 5; do login one@example.org wrong >/dev/null; done; browser login one@example.org "$PW" locked
head_ "Redis is down, correct password"; docker compose stop redis >/dev/null 2>&1; sleep 2; browser login user@example.org "$PW" redis-down
login user@example.org "$PW"; curl -sS $ORIGIN/readyz; echo
sh_ 'docker compose logs --no-log-prefix --since 1m api | grep -o "Login lockout check failed[^\"]*" | sort | uniq -c'
docker compose up -d >/dev/null 2>&1; docker compose up -d --wait api worker >/dev/null 2>&1; browser login user@example.org "$PW" redis-back
sleep 61
head_ "too many requests from one address"; for _ in $(seq 1 22); do login user@example.org "$PW" >/dev/null; done; browser login user@example.org "$PW" rate-limited
sleep 61
head_ "database is stopped"; docker compose stop postgres >/dev/null 2>&1; browser login user@example.org "$PW" database-down; docker compose up -d >/dev/null 2>&1; docker compose up -d --wait api worker >/dev/null 2>&1
head_ "API is stopped"; docker compose stop api >/dev/null 2>&1; browser login user@example.org "$PW" api-down; docker compose up -d --wait api >/dev/null 2>&1
head_ "password reset without email delivery"; browser forgot user@example.org x forgot
sleep 61
head_ "worker stopped: waiting"; docker compose stop worker >/dev/null 2>&1; browser upload user@example.org "$PW" worker-down
head_ "three active"; T=$(token busy@example.org "$PW"); for i in 1 2 3; do printf 'sample_id,sex\n%s,male\n' "$i$RANDOM" > /tmp/t.csv; curl -sS "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/tmp/t.csv -F mode=schema >/dev/null; done; browser upload busy@example.org "$PW" three-active
head_ "queue full"; set_env JOB_MAX_QUEUE_DEPTH 2; docker compose up -d --wait --no-deps api >/dev/null 2>&1; browser upload user@example.org "$PW" queue-full; sed -i '/^JOB_MAX_QUEUE_DEPTH/d' .env
head_ "quota"; set_env JOB_QUOTA_PER_USER 2; set_env JOB_MAX_ACTIVE_PER_USER 0; docker compose up -d --wait --no-deps api >/dev/null 2>&1; browser upload busy@example.org "$PW" quota; sed -i '/^JOB_QUOTA_PER_USER/d;/^JOB_MAX_ACTIVE_PER_USER/d' .env
docker compose up -d --wait api worker >/dev/null 2>&1; sleep 61
head_ "upload while Redis is down"; docker compose stop redis >/dev/null 2>&1; T=$(token user@example.org "$PW"); echo "token while Redis is down: ${T:0:10}"; docker compose up -d >/dev/null 2>&1; docker compose up -d --wait api worker >/dev/null 2>&1
head_ "a job that fails"; set_env JOB_RETRY_DELAY_SEC 1; set_env MAX_UPLOAD_MB 50; docker compose up -d --wait api worker >/dev/null 2>&1; docker compose exec -T worker sh -c 'true'; docker compose exec -T -u 0 worker sh -c 'chmod 000 /metadata_samples 2>/dev/null; true'
docker compose stop worker >/dev/null 2>&1; (sleep 9; ST=$(psql_ -Atc "select study_id from job_runs order by id desc limit 1"); docker compose exec -T api sh -c "rm -f /app/data/uploads/$ST*"; docker compose up -d worker >/dev/null 2>&1) & WAIT=75000 browser upload user@example.org "$PW" job-failed; wait
head_ "too large"; set_env MAX_UPLOAD_ROWS 0; docker compose up -d --wait api >/dev/null 2>&1; T=$(token user@example.org "$PW"); head -c 70000000 /dev/zero | tr '\0' 'a' > /tmp/big.csv
curl -sS "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/tmp/big.csv -F mode=schema -w '\n<HTTP %{http_code}>\n' | tail -3
head -c 51500000 /tmp/big.csv > /tmp/b2.csv; curl -sS "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/tmp/b2.csv -F mode=schema -w '\n<HTTP %{http_code}>\n' | tail -3
set_env MAX_UPLOAD_ROWS 10; docker compose up -d --wait api >/dev/null 2>&1; (echo a,b; for i in $(seq 1 20); do echo "$i,x"; done) > /tmp/rows.csv; curl -sS "$ORIGIN/api/v1/harmonize" -H "Authorization: Bearer $T" -F file=@/tmp/rows.csv -F mode=schema -w '\n<HTTP %{http_code}>\n' | tail -3
head_ "no certificate"; docker compose stop caddy >/dev/null 2>&1; browser open x x caddy-stopped
dns_clear; docker volume rm -f metaharmonizer_caddy_data >/dev/null 2>&1; docker compose rm -sf caddy caddy-volume-init >/dev/null 2>&1; docker volume rm -f metaharmonizer_caddy_data >/dev/null 2>&1; docker compose up -d >/dev/null 2>&1; sleep 8; browser open x x no-certificate