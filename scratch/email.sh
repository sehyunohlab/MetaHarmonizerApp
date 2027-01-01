#!/usr/bin/env bash
# What the log says for each of Resend's documented refusals, answered by a proxy.
set -uo pipefail
source scratch/lib.sh
write_env; set_env RESEND_API_KEY "re_$(openssl rand -hex 12)"
site_up
PW=Pw-$(openssl rand -hex 12); account admin@example.org admin "$PW"
mkdir -p /tmp/mitm /tmp/out && chmod 777 /tmp/mitm /tmp/out
cat > /tmp/out/answer.py <<'EOF'
import json, pathlib
from mitmproxy import http
def request(flow):
    status, name, message = pathlib.Path("/out/answer.txt").read_text().strip().split("|")
    flow.response = http.Response.make(int(status), json.dumps({"statusCode": int(status), "name": name, "message": message}), {"Content-Type": "application/json"})
EOF
echo '200|ok|ok' > /tmp/out/answer.txt
docker run -d --name mitm --network metaharmonizer_default -v /tmp/mitm:/conf -v /tmp/out:/out mitmproxy/mitmproxy mitmdump -q --set confdir=/conf -s /out/answer.py >/dev/null 2>&1; sleep 8
ls /tmp/mitm
cat > /tmp/p/mitm.yml <<'EOF'
services:
  api:
    environment: {HTTPS_PROXY: "http://mitm:8080", NO_PROXY: "localhost,127.0.0.1,redis,postgres", SSL_CERT_FILE: /mitm/mitmproxy-ca-cert.pem}
    volumes: ["/tmp/mitm:/mitm:ro"]
EOF
set_env COMPOSE_FILE docker-compose.yml:docker-compose.prod.yml:/tmp/p/pebble.yml:/tmp/p/mitm.yml
docker compose up -d --wait api 2>&1 | tail -1
n=0
while read -r line; do
  n=$((n+1)); echo "$line" > /tmp/out/answer.txt; echo "### Resend answers: $line"; sleep 4
  register "sim$n@example.org" "$PW" | tail -1; sleep 1
  docker compose logs --no-log-prefix --since 4s api | grep -iE 'resend' | grep -oE '"message": "[^"]*"|(Client|Server) error[^\\]*|httpx?[.a-zA-Z]*Error' | sort -u
done <<'EOF'
200|ok|ok
401|validation_error|API key is invalid
403|restricted_api_key|API key is not active
403|validation_error|The `harmonize.example.org` domain is not verified. Please, add and verify your domain.
403|validation_error|You can only send testing emails to your own email address (`owner@example.org`). To send emails to other recipients, please verify a domain at resend.com/domains, and change the `from` address to an email using this domain.
422|validation_error|Invalid `from` field.
429|rate_limit_exceeded|Too many requests. Please limit the number of requests per second.
429|daily_quota_exceeded|You have exceeded your daily email sending quota.
500|application_error|An unexpected error occurred.
EOF
echo "--- does any part of Resend's reason reach the log?"
docker compose logs --no-log-prefix api | grep -cE 'not verified|testing emails|not active|daily email sending quota'