#!/usr/bin/env bash
# Certificate and domain failures: Let's Encrypt's staging server for its real
# messages, Pebble for causing and repairing them.
set -uo pipefail
source scratch/lib.sh
write_env
caddylog() { docker logs "$1" 2>&1 | jq -rc 'select(.level=="error" or .level=="warn") | "\(.level) | \(.logger) | \(.msg) | \(.error // .problem // "")"' 2>/dev/null | sort -u | sed -E "s/$IP/<runner>/g; s/${IP//./-}/<runner>/g" | cut -c1-700; }
IP=$(curl -fsS --retry 3 https://checkip.amazonaws.com)
staging() { # NAME DOMAIN [EMAIL]: the shipped Caddyfile against Let's Encrypt staging
  sed 's|^\temail {$ACME_EMAIL}|&\n\tacme_ca https://acme-staging-v02.api.letsencrypt.org/directory|' Caddyfile.prod > /tmp/Caddyfile.staging
  docker run -d --name "$1" -e DOMAIN="$2" -e ACME_EMAIL="${3:-ops@metaharmonizer.online}" -v /tmp/Caddyfile.staging:/etc/caddy/Caddyfile:ro caddy:2-alpine >/dev/null 2>&1
}
head_ "A. Let's Encrypt staging"
staging nxdomain "troubleshooting-$(openssl rand -hex 6).org"
staging timeout "${IP//./-}.sslip.io"
staging private "10-0-0-5.sslip.io"
staging wrongserver "sehyunohlab.github.io"
staging contact "troubleshooting-$(openssl rand -hex 6).org" ops@example.org
staging wrongname "harmonize"
staging withscheme "https://troubleshooting-$(openssl rand -hex 6).org"
sleep 100
for c in nxdomain timeout private wrongserver contact wrongname withscheme; do echo "### $c"; docker ps -a --filter name="$c" --format '{{.Status}}'; caddylog "$c"; done
docker rm -f nxdomain timeout private wrongserver contact wrongname withscheme >/dev/null 2>&1

head_ "B. no record yet, with Pebble"
docker compose build --quiet api web >/dev/null 2>&1
docker compose up -d --wait api worker >/dev/null 2>&1
VALID=150 pebble_up
docker compose up -d >/dev/null 2>&1; sleep 12
grep -q harmonize.example.org /etc/hosts || echo '127.0.0.1 harmonize.example.org' | sudo tee -a /etc/hosts >/dev/null
show curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/
sh_ 'curl -sS -m 10 -I http://harmonize.example.org/ | head -5'
sh_ "docker compose logs --no-log-prefix caddy | grep 'could not get certificate' | cut -c1-500"
sh_ "docker compose logs --no-log-prefix caddy | grep -E 'will retry' | cut -c1-500"
show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
dns_a "$(ip_of "$(docker compose ps -q caddy)")"
sh_ 'docker compose restart caddy'
wait_cert; trust_site
show curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz
sh_ "echo | openssl s_client -connect harmonize.example.org:443 -servername harmonize.example.org 2>/dev/null | openssl x509 -noout -issuer -dates"

head_ "C. the certificate cannot be renewed and expires"
dns_clear
echo "record removed; certificate is valid for 150 s"; sleep 170
show curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz
sh_ "echo | openssl s_client -connect harmonize.example.org:443 -servername harmonize.example.org 2>/dev/null | openssl x509 -noout -issuer -dates"
sh_ "docker compose logs --no-log-prefix --since 3m caddy | grep -E '\"level\":\"(error|warn)\"' | jq -rc '[.logger,.msg,(.error//\"\")]|@tsv' | sort | uniq -c | cut -c1-500"
dns_a "$(ip_of "$(docker compose ps -q caddy)")"
sh_ 'docker compose restart caddy'; sleep 12
show curl -sS -m 10 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz

head_ "D. the site by another name or by address"
show curl -sS -m 10 -k -o /dev/null -w 'HTTP %{http_code}\n' https://127.0.0.1/
head_ "E. the API is down behind Caddy"
docker compose stop api >/dev/null 2>&1
show curl -sS -m 20 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz
show curl -sS -m 20 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/
sh_ "docker compose logs --no-log-prefix --since 1m caddy | tail -2 | cut -c1-400"
docker compose up -d --wait api >/dev/null 2>&1
show curl -sS -m 20 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz
head_ "F. Caddy is not running"
docker compose stop caddy >/dev/null 2>&1
show curl -sS -m 20 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/readyz
head_ "G. a build that fails leaves the site without pages"
docker compose down >/dev/null 2>&1; docker volume rm metaharmonizer_web_dist >/dev/null 2>&1
docker compose up -d caddy --no-deps >/dev/null 2>&1; sleep 4
show curl -sS -m 20 -o /dev/null -w 'HTTP %{http_code}\n' $ORIGIN/