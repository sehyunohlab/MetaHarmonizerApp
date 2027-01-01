# Helpers for the throwaway tests of docs/troubleshooting.md.
export DEBIAN_FRONTEND=noninteractive
ORIGIN=https://harmonize.example.org
set_env() { sed -i -E "/^#? ?$1=/d" .env; printf '%s=%s\n' "$1" "$2" >> .env; }
head_() { printf '\n================ %s\n' "$*"; }
quiet() { tr '\r' '\n' | grep -vE 'Pulling fs layer|Waiting|Verifying Checksum|Download complete|Extracting|Pull complete|Downloading|^ *#[0-9]+ |MiB \([0-9]+%\)|has no corpus the engine can use|Already exists|^\s*$'; }
# show CMD...: print the command, its output and its exit status.
show() { printf '\n$ %s\n' "$*"; "$@" 2>&1 | quiet; printf '=> exit %s\n' "${PIPESTATUS[0]}"; }
# sh_ 'command line': the same for a line with pipes.
sh_() { printf '\n$ %s\n' "$1"; bash -c "$1" 2>&1 | quiet; printf '=> exit %s\n' "${PIPESTATUS[0]}"; }
secret() { openssl rand -hex 32; }

# The .env DEPLOY.md section 2 asks for, with random secrets and the mock engine.
write_env() {
  cp .env.example .env; chmod 600 .env
  set_env COMPOSE_FILE docker-compose.yml:docker-compose.prod.yml
  set_env DOMAIN harmonize.example.org
  set_env ACME_EMAIL ops@mail.example.net
  set_env JWT_SECRET "$(secret)"
  set_env POSTGRES_PASSWORD "$(secret)"
  set_env JOB_MODE queue
  set_env ALLOWED_EMAIL_DOMAINS example.org
  set_env CORS_ORIGINS "$ORIGIN"
  set_env APP_BASE_URL "$ORIGIN"
  set_env EMAIL_FROM "MetaHarmonizer <no-reply@harmonize.example.org>"
  set_env HIBP_CHECK false
  set_env ENGINE_IMPL mock
}
ip_of() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"; }

# Pebble, Let's Encrypt's own test server, in Let's Encrypt's place, with a DNS
# server the test controls. VALID is the certificate lifetime in seconds.
pebble_up() {
  mkdir -p /tmp/p
  local P=https://raw.githubusercontent.com/letsencrypt/pebble/main/test
  curl -fsSL --retry 5 $P/certs/pebble.minica.pem -o /tmp/p/ca.pem
  curl -fsSL --retry 5 $P/config/pebble-config.json | jq ".pebble.httpPort=80 | .pebble.tlsPort=443 | .pebble.certificate=\"/test/certs/localhost/cert.pem\" | .pebble.privateKey=\"/test/certs/localhost/key.pem\" | (.pebble.profiles[]?.validityPeriod) = ${VALID:-7776000} | .pebble.certificateValidityPeriod=${VALID:-7776000}" > /tmp/p/pebble.json
  sed 's|^\temail {$ACME_EMAIL}|&\n\tacme_ca https://pebble:14000/dir\n\tacme_ca_root /ca.pem|' Caddyfile.prod > /tmp/p/Caddyfile
  docker network inspect metaharmonizer_default >/dev/null 2>&1 || docker compose up -d redis >/dev/null 2>&1
  docker run -d --name dns --network metaharmonizer_default ghcr.io/letsencrypt/pebble-challtestsrv:latest -defaultIPv6 "" -defaultIPv4 "" -http01 "" -https01 "" -tlsalpn01 "" -doh "" >/dev/null 2>&1
  DNS=$(ip_of dns)
  cat > /tmp/p/pebble.yml <<EOF
services:
  caddy:
    volumes: ["/tmp/p/Caddyfile:/etc/caddy/Caddyfile:ro", "/tmp/p/ca.pem:/ca.pem:ro"]
  pebble:
    image: ghcr.io/letsencrypt/pebble:latest
    command: ["-config", "/cfg.json", "-strict", "-dnsserver", "${DNS}:8053"]
    environment: {PEBBLE_VA_NOSLEEP: "1", PEBBLE_WFE_NONCEREJECT: "0"}
    ports: ["127.0.0.1:15000:15000"]
    volumes: ["/tmp/p/pebble.json:/cfg.json:ro"]
EOF
  set_env COMPOSE_FILE docker-compose.yml:docker-compose.prod.yml:/tmp/p/pebble.yml
  docker compose up -d pebble >/dev/null 2>&1
}
dns_a() { curl -fsS -X POST -d "{\"host\":\"harmonize.example.org\",\"addresses\":[\"$1\"]}" "http://${DNS}:8055/add-a" >/dev/null; }
dns_clear() { curl -fsS -X POST -d '{"host":"harmonize.example.org"}' "http://${DNS}:8055/clear-a" >/dev/null; }
# The runner opens the site under its own name and trusts its certificate.
trust_site() {
  grep -q harmonize.example.org /etc/hosts || echo '127.0.0.1 harmonize.example.org' | sudo tee -a /etc/hosts >/dev/null
  curl -fsSk --retry 10 --retry-delay 1 --retry-all-errors https://127.0.0.1:15000/roots/0 | sudo tee /usr/local/share/ca-certificates/pebble-root.crt >/dev/null
  sudo update-ca-certificates >/dev/null 2>&1
}
wait_cert() { for _ in $(seq 1 90); do docker compose logs caddy 2>/dev/null | grep -q 'certificate obtained successfully' && return 0; sleep 1; done; echo "no certificate"; return 1; }
# The whole site at $ORIGIN, as an operator has it after DEPLOY.md section 7.
site_up() {
  docker compose build --quiet api web >/dev/null 2>&1 || docker compose build api web 2>&1 | tail -20
  docker compose up -d --wait api worker >/dev/null 2>&1
  pebble_up
  for _ in 1 2 3 4; do
    docker compose up -d > /tmp/up.log 2>&1
    [[ -n "$(docker compose ps -q --status running caddy)" ]] && break
    grep -iE 'error' /tmp/up.log | tail -2; sleep 3
  done
  dns_a "$(ip_of "$(docker compose ps -q caddy)")"
  docker compose restart caddy >/dev/null 2>&1
  wait_cert; trust_site
  curl -fsS --retry 30 --retry-delay 1 --retry-all-errors -o /dev/null -w 'site: %{http_code}\n' $ORIGIN/readyz
}
# A real browser at the site: browser ACTION [ARGS], prints what is on the screen.
browser_up() {
  (cd e2e && npm ci --silent >/dev/null 2>&1 && npx playwright install --with-deps chromium >/dev/null 2>&1)
  sudo apt-get install -y -qq libnss3-tools >/dev/null 2>&1
  mkdir -p "$HOME/.pki/nssdb" shots; certutil -d "sql:$HOME/.pki/nssdb" -N --empty-password 2>/dev/null
  certutil -d "sql:$HOME/.pki/nssdb" -A -t 'C,,' -n pebble -i /usr/local/share/ca-certificates/pebble-root.crt
  cp scratch/browser.mjs e2e/browser.mjs
}
browser() { (cd e2e && ORIGIN=$ORIGIN timeout 120 node browser.mjs "$@" 2>&1 | tail -8); }
account() { # account EMAIL ROLE PASSWORD
  SEED_EMAIL=$1 SEED_ROLE=$2 SEED_PASSWORD=$3 docker compose --profile seed run --rm seed 2>/dev/null | grep -E 'created|exists' ; }
api() { # api METHOD PATH [curl args]: prints status and body
  local m=$1 p=$2; shift 2
  curl -sS -m 60 -X "$m" "$ORIGIN/api/v1$p" -w '\n<HTTP %{http_code}>\n' "$@"; }
login() { api POST /auth/login -H 'Content-Type: application/json' -d "{\"email\":\"$1\",\"password\":\"$2\"}"; }
token() { curl -sS "$ORIGIN/api/v1/auth/login" -H 'Content-Type: application/json' -d "{\"email\":\"$1\",\"password\":\"$2\"}" | jq -r .access_token; }
register() { api POST /auth/register -H 'Content-Type: application/json' -d "{\"email\":\"$1\",\"password\":\"$2\",\"name\":\"Test\"}"; }