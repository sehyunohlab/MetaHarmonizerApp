#!/usr/bin/env bash
# A worker that is killed while it runs a job, by hand and by the kernel.
set -uo pipefail
source scratch/lib.sh
write_env; set_env ENGINE_IMPL metaharmonizer
docker compose build --quiet api web >/dev/null 2>&1
docker compose --profile kb run --rm kb-import 2>&1 | tail -1
docker compose up -d --wait api worker >/dev/null 2>&1
PW=Pw-$(openssl rand -hex 12); account admin@example.org admin "$PW"
inapi() { docker compose exec -T api curl -sS -m 100 "$@"; }
T=$(inapi -X POST -H 'Content-Type: application/json' -d "{\"email\":\"admin@example.org\",\"password\":\"$PW\"}" http://localhost:8000/api/v1/auth/login | jq -r .access_token)
psql_() { docker compose exec -T postgres psql -U mh -d metaharmonizer "$@"; }
submit() { docker compose cp metadata_samples/new_meta.csv api:/tmp/n.csv >/dev/null 2>&1; inapi -H "Authorization: Bearer $T" -F file=@/tmp/n.csv -F mode=both -F target_schema="$1" -w ' <HTTP %{http_code}>\n' http://localhost:8000/api/v1/harmonize; }
jobs() { psql_ -Atc "select id,state,attempt,coalesce(error_code,''),left(coalesce(error_message,''),90) from job_runs order by id"; }
watch_() { local last='' now; for _ in $(seq 1 "$1"); do now=$(jobs | tr '\n' ';'); [[ "$now" != "$last" ]] && echo "$(date -u +%T) $now worker: $(docker compose ps -a --format '{{.Status}}' worker)"; last=$now; grep -qE 'queued|running' <<< "$now" || return 0; sleep 20; done; echo "still not finished"; }
head_ "0. a normal run, for the time it takes"; date -u +%T; submit omicsmlprepo_cbio; watch_ 60
head_ "1. a planned restart during a job"; submit cbioportal; sleep 12; jobs; docker compose restart worker >/dev/null 2>&1; echo "restarted $(date -u +%T)"; watch_ 120
head_ "2. the worker is killed during a job"; psql_ -qc "delete from engine_proposals"; submit gdc; sleep 12; jobs
docker inspect "$(docker compose ps -q worker)" --format '{{.State.Pid}}' | xargs sudo kill -9; echo "killed $(date -u +%T)"; sleep 3
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' worker
sh_ 'docker inspect "$(docker compose ps -q worker)" --format "restarts={{.RestartCount}} oom={{.State.OOMKilled}}"'
inapi -H "Authorization: Bearer $T" http://localhost:8000/api/v1/jobs/"$(psql_ -Atc 'select study_id from job_runs order by id desc limit 1')"; echo
watch_ 180
head_ "3. not enough memory"; psql_ -qc "delete from engine_proposals"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
docker update --memory 650m --memory-swap 650m "$(docker compose ps -q worker)" >/dev/null; date -u +%T; submit cmd; sleep 60; jobs | tail -1
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' worker
sh_ 'docker inspect "$(docker compose ps -q worker)" --format "restarts={{.RestartCount}} oom={{.State.OOMKilled}} exit={{.State.ExitCode}}"'
sh_ 'sudo journalctl -k --since "10 min ago" --no-pager | grep -iE "out of memory|oom-kill|Killed process" | tail -4 | cut -c1-260'
sh_ 'sudo dmesg -T | grep -iE "out of memory|Killed process" | tail -3 | cut -c1-260'
sh_ 'docker events --since 30m --until 0s --filter event=oom --filter event=die --format "{{.Actor.Attributes.name}} {{.Action}} {{.Actor.Attributes.exitCode}}" | sort | uniq -c'
docker update --memory 0 --memory-swap 0 "$(docker compose ps -q worker)" >/dev/null 2>&1; docker compose up -d --force-recreate --wait worker >/dev/null 2>&1; echo "memory limit removed $(date -u +%T)"; watch_ 120