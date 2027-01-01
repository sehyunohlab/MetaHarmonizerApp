#!/usr/bin/env bash
# A renewal that fails for days, here in minutes: a 30-minute certificate whose
# name stops resolving. Caddy renews in the last third of a certificate's life.
set -uo pipefail
source scratch/lib.sh
write_env; VALID=1800 site_up
sh_ "echo | openssl s_client -connect harmonize.example.org:443 -servername harmonize.example.org 2>/dev/null | openssl x509 -noout -enddate"
dns_clear; echo "record removed at $(date -u +%T)"
for _ in $(seq 1 8); do
  sleep 285; echo "--- $(date -u +%T)"
  docker compose logs --no-log-prefix --since 5m caddy | jq -rc 'select(.level=="error" or (.logger//"" | test("tls.renew|tls.cache.maintenance|tls.obtain"))) | [.level,.logger,.msg,(.error//"")]|@tsv' 2>/dev/null | sort | uniq -c | cut -c1-420
  curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz 2>&1 | head -1
done
sh_ "echo | openssl s_client -connect harmonize.example.org:443 -servername harmonize.example.org 2>/dev/null | openssl x509 -noout -enddate"
sh_ "docker compose logs --no-log-prefix caddy | grep 'could not get certificate' | tail -2 | cut -c1-400"
browser_up; browser open x x expired
dns_a "$(ip_of "$(docker compose ps -q caddy)")"; echo "record corrected"
sh_ 'docker compose restart caddy'; sleep 15
curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz
sh_ "echo | openssl s_client -connect harmonize.example.org:443 -servername harmonize.example.org 2>/dev/null | openssl x509 -noout -enddate"