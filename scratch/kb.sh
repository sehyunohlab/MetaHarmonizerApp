#!/usr/bin/env bash
# The knowledge base: missing, mismatched, not updated. Real engine, real bundle.
set -uo pipefail
source scratch/lib.sh
write_env; set_env ENGINE_IMPL metaharmonizer
docker compose build --quiet api web >/dev/null 2>&1
PW=Pw-$(openssl rand -hex 12)
kbq() { quiet | grep -vE ' - INFO - |OntoMap|FAISSSQLite|Batches|ConceptTable|SynonymDict|NCIDb'; }
inapi() { docker compose exec -T api curl -sS -m 100 "$@"; }
tok() { inapi -X POST -H 'Content-Type: application/json' -d "{\"email\":\"admin@example.org\",\"password\":\"$PW\"}" http://localhost:8000/api/v1/auth/login | jq -r .access_token; }
run_sample() { inapi -H "Authorization: Bearer $T" -F mode="${1:-both}" -w '\n<HTTP %{http_code}>\n' http://localhost:8000/api/v1/samples/cptac_clinical_demo/harmonize; }
psql_() { docker compose exec -T postgres psql -U mh -d metaharmonizer "$@"; }
head_ "1. started without the import"
sh_ 'time timeout 300 docker compose up -d --wait api worker 2>&1 | tail -8'
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
sh_ 'docker compose exec -T api curl -sS -w " <HTTP %{http_code}>" http://localhost:8000/readyz'
account admin@example.org admin "$PW"; T=$(tok); run_sample both; run_sample schema
head_ "2. imports that fail"
GOOD=$(sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-f]{64}).*/\1/p' .env.example)
set_env KB_BUNDLE_SHA256 "$(printf '0%.0s' $(seq 1 64))"; echo "--- a checksum no release has"
sh_ 'docker compose --profile kb run --rm kb-import 2>&1 | tail -4'
echo "--- the old address in .env, with another checksum"; set_env KB_BUNDLE_URL https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-latest/kb_offline_bundle.tar.gz
sh_ 'docker compose --profile kb run --rm kb-import 2>&1 | tail -3'
mkdir -p /tmp/mirror; printf 'not the bundle' | gzip > /tmp/mirror/kb_offline_bundle.tar.gz; (cd /tmp/mirror && python3 -m http.server 9000 >/tmp/mirror.log 2>&1 &)
GW=$(docker network inspect metaharmonizer_default --format '{{(index .IPAM.Config 0).Gateway}}')
echo "--- a mirror of your own that holds another bundle"; set_env KB_BUNDLE_URL "http://$GW:9000/kb_offline_bundle.tar.gz"; set_env KB_BUNDLE_SHA256 "$GOOD"
sh_ 'docker compose --profile kb run --rm kb-import 2>&1 | tail -3'
sed -i '/^KB_BUNDLE_URL/d' .env
echo "--- a leftover file in ./kb"; sudo mkdir -p kb; sudo cp /tmp/mirror/kb_offline_bundle.tar.gz kb/
sh_ 'docker compose --profile kb run --rm kb-import 2>&1 | tail -3'; sudo rm -f kb/kb_offline_bundle.tar.gz
echo "--- no connection to GitHub"; sudo iptables -I DOCKER-USER -p tcp --dport 443 ! -d 172.16.0.0/12 -j DROP
sh_ 'timeout 200 docker compose --profile kb run --rm kb-import 2>&1 | tail -3'; sudo iptables -D DOCKER-USER -p tcp --dport 443 ! -d 172.16.0.0/12 -j DROP
head_ "3. the import works, the running API notices"
docker compose --profile kb run --rm kb-import 2>&1 | kbq | tail -6
for i in $(seq 1 30); do R=$(docker compose exec -T api curl -sS http://localhost:8000/readyz); echo "$R" | grep -q '"ready":true' && { echo "ready after about $((i*5)) s: $R"; break; }; sleep 5; done
T=$(tok); run_sample both | tail -1; docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
head_ "4. .env names other volumes than the import filled"
cp .env /tmp/env.good; set_env ENGINE_CACHE_VOLUME metaharmonizer_engine_cache_typo; docker compose up -d >/dev/null 2>&1; sleep 12
sh_ 'docker compose exec -T api curl -sS -w " <HTTP %{http_code}>" http://localhost:8000/readyz'
sh_ "grep -E '^(ENGINE_CACHE|CORPUS_DATA|HF_CACHE)_VOLUME=' .env"; sh_ 'docker volume ls --format "{{.Name}}" | grep -E "engine_cache|corpus_data|hf_cache"'
cp /tmp/env.good .env; docker compose up -d --wait api worker >/dev/null 2>&1
head_ "5. a job that reaches its time limit"
set_env JOB_HARD_TIMEOUT_SEC 61; docker compose up -d --wait api worker >/dev/null 2>&1; T=$(tok)
docker compose cp metadata_samples/new_meta.csv api:/tmp/new_meta.csv >/dev/null 2>&1
inapi -H "Authorization: Bearer $T" -F file=@/tmp/new_meta.csv -F mode=both -w '\n<HTTP %{http_code}>\n' http://localhost:8000/api/v1/harmonize; sleep 45
psql_ -c "select id,state,attempt,error_code,left(error_message,110) m, finished_at-started_at took from job_runs order by id desc limit 3"
sh_ "docker compose logs --no-log-prefix worker | grep -E 'harmonize job [0-9]+ failed' | grep -oE '\"message\": \"[^\"]*\"|PermanentJobError: [^\\\\]*' | tail -3"
set_env JOB_HARD_TIMEOUT_SEC 900; docker compose up -d --wait api worker >/dev/null 2>&1
head_ "6. the worker runs out of memory"
T=$(tok); docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
docker update --memory 700m --memory-swap 700m "$(docker compose ps -q worker)" >/dev/null 2>&1
inapi -H "Authorization: Bearer $T" -F file=@/tmp/new_meta.csv -F mode=both -F target_schema=cmd -w '\n<HTTP %{http_code}>\n' http://localhost:8000/api/v1/harmonize; sleep 60
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' worker
sh_ 'docker inspect "$(docker compose ps -q worker)" --format "restarts={{.RestartCount}} oom={{.State.OOMKilled}} exit={{.State.ExitCode}}"'
sh_ 'docker events --since 5m --until 0s --filter event=oom --filter event=die --format "{{.Actor.Attributes.name}} {{.Action}} {{.Actor.Attributes.exitCode}}"'
sh_ 'journalctl -k --since "5 min ago" --no-pager | grep -iE "out of memory|oom-kill" | tail -3 | cut -c1-220'
sh_ 'docker compose logs --no-log-prefix worker | tail -5 | cut -c1-300'
psql_ -c "select id,state,attempt,error_code,left(error_message,110) m from job_runs order by id desc limit 2"
docker compose up -d --force-recreate --wait worker >/dev/null 2>&1; sleep 30
psql_ -c "select id,state,attempt,error_code,left(error_message,110) m from job_runs order by id desc limit 2"