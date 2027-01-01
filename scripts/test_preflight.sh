#!/usr/bin/env bash
# Runs preflight.py on this machine: once correctly configured, then once for each
# misconfiguration it must catch. Docker, Compose, Git, name lookups and the disk
# are the real ones. Only Resend is a stand-in, because its answers need an account.
#
# Meant for CI runners: it edits /etc/hosts and fills the disk, and undoes both.
set -Eeuo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -e .env ]]; then
  echo "This test writes its own .env. Move yours away first." >&2
  exit 1
fi

tmp=$(mktemp -d)
docker=$(command -v docker)
docker_root=$(docker info --format '{{.DockerRootDir}}')
filler=$docker_root/preflight-filler
cleanup() {
  if [[ -n ${resend_pid:-} ]]; then kill "$resend_pid"; fi
  if [[ -e $tmp/hosts ]]; then sudo cp "$tmp/hosts" /etc/hosts; fi
  sudo rm -f "$filler"
  rm -rf .env "$tmp"
}
trap cleanup EXIT

# ── Names, as this machine's resolver sees them ──────────────────────────────
own_address=$(curl -fsS --retry 5 https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p')
cp /etc/hosts "$tmp/hosts"
sudo tee -a /etc/hosts >/dev/null <<EOF
$own_address harmonize.example.org stale.example.org
2001:4860:4860::8888 stale.example.org
8.8.8.8 elsewhere.example.org
10.1.2.3 internal.example.org
EOF

# ── Resend: an HTTPS proxy that answers for api.resend.com itself ────────────
api_key=re_$(openssl rand -hex 12)
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=api.resend.com \
  -addext subjectAltName=DNS:api.resend.com -keyout "$tmp/key.pem" -out "$tmp/cert.pem" 2>/dev/null
cat >"$tmp/resend.py" <<'EOF'
import json, ssl, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

directory, api_key, verified_domain = sys.argv[1:]
tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
tls.load_cert_chain(f"{directory}/cert.pem", f"{directory}/key.pem")


class Resend(BaseHTTPRequestHandler):
    def do_CONNECT(self):
        self.send_response(200)
        self.end_headers()
        self.connection = tls.wrap_socket(self.connection, server_side=True)
        self.rfile, self.wfile = self.connection.makefile("rb"), self.connection.makefile("wb", 0)
        self.close_connection = False

    def do_POST(self):
        email = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        domain = email["from"].rpartition("@")[2].strip(">")
        if self.headers["Authorization"] != f"Bearer {api_key}":
            self.answer(401, name="validation_error", message="API key is invalid")
        elif domain != verified_domain:
            message = f"The {domain} domain is not verified. Please, add and verify your domain on https://resend.com/domains"
            self.answer(403, name="validation_error", message=message)
        else:
            self.answer(200, id="49a3999c-0ce1-4ea6-ab68-afcd6dc2e794")

    def answer(self, status, **body):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps({"statusCode": status, **body}).encode())


server = HTTPServer(("127.0.0.1", 0), Resend)
with open(f"{directory}/port", "w") as file:
    print(server.server_port, file=file)
server.serve_forever()
EOF
python3 "$tmp/resend.py" "$tmp" "$api_key" harmonize.example.org 2>/dev/null &
resend_pid=$!
until [[ -s $tmp/port ]]; do sleep 0.1; done
cat /etc/ssl/certs/ca-certificates.crt "$tmp/cert.pem" >"$tmp/trusted.pem"
port=$(<"$tmp/port")
export SSL_CERT_FILE=$tmp/trusted.pem https_proxy=http://127.0.0.1:$port no_proxy=1.1.1.1

# ── Helpers ──────────────────────────────────────────────────────────────────
jwt_secret=$(openssl rand -hex 32)
database_password=$(openssl rand -hex 32)
configured=(
  COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
  DOMAIN=harmonize.example.org
  ACME_EMAIL=operations@lab.example.edu
  APP_BASE_URL=https://harmonize.example.org
  CORS_ORIGINS=https://harmonize.example.org
  JWT_SECRET="$jwt_secret"
  POSTGRES_PASSWORD="$database_password"
  JOB_MODE=queue
  ALLOWED_EMAIL_DOMAINS=lab.example.edu
  ANONYMOUS_ACCESS_ENABLED=false
  MAX_UPLOAD_ROWS=2000
  RESEND_API_KEY="$api_key"
  "EMAIL_FROM=MetaHarmonizer <no-reply@harmonize.example.org>"
)

# configure [NAME=value]...: the shipped .env.example, configured, with these changes.
configure() {
  { cat .env.example; printf '%s\n' "${configured[@]}" "$@"; } >.env
}

shipped() { sed -n "s/^$1=//p" .env.example; }

# check <exit status> <failing checks, comma-separated> <text in the output> [option]...
check() {
  local expected=$1 checks=$2 text=$3 output status=0 failed secret
  shift 3
  output=$(python3 scripts/preflight.py "${address_options[@]}" "$@" 2>&1) || status=$?
  printf '\n### %s\n%s\n' "$text" "$output"
  failed=$(sed -n 's/^FAIL  //p' <<<"$output" | paste -sd, -)
  if [[ $status != "$expected" || $failed != "$checks" || $output != *"$text"* ]]; then
    echo "::error::Expected exit status $expected, failing checks '$checks' and the text: $text"
    exit 1
  fi
  for secret in "$api_key" "$jwt_secret" "$database_password"; do
    if [[ $output == *"$secret"* ]]; then
      echo "::error::The output contains a secret."
      exit 1
    fi
  done
}
passes() { check 0 "" "$@"; }
fails() { check 1 "$@"; }
address_options=()

# ── A correctly configured host ──────────────────────────────────────────────
configure
passes "This host is ready."

configure DOMAIN=elsewhere.example.org {APP_BASE_URL,CORS_ORIGINS}=https://elsewhere.example.org
passes "PASS  Domain" --expect-address 8.8.8.8

# From here to the Domain section, the script need not ask the internet for this host's address.
address_options=(--expect-address "$own_address")

configure DEPLOYMENT_PROFILE=demo ALLOWED_EMAIL_DOMAINS='*' ANONYMOUS_ACCESS_ENABLED=true MAX_UPLOAD_ROWS=0
passes "PASS  Demonstrator values"

configure RESEND_API_KEY=
passes "SKIP  Email sender" --no-email

# ── Environment variables ────────────────────────────────────────────────────
for name in APP_BASE_URL CORS_ORIGINS JWT_SECRET POSTGRES_PASSWORD JOB_MODE KB_BUNDLE_SHA256; do
  configure "$name="
  fails "Environment variables" "$name is not set."
done
# Compose refuses the production files without these two, so the ports stay unchecked.
configure DOMAIN=
fails "Environment variables,Domain,Database and cache ports" "DOMAIN is not set."
configure ACME_EMAIL=
fails "Environment variables,Database and cache ports" "ACME_EMAIL is not set."

configure APP_BASE_URL=http://localhost:5173
fails "Environment variables" "APP_BASE_URL=http://localhost:5173 is not valid."
configure ACME_EMAIL=operations@example.org
fails "Environment variables" "ACME_EMAIL=operations@example.org is not valid."

# ── Demonstrator values in a production profile ──────────────────────────────
configure ALLOWED_EMAIL_DOMAINS='*'
fails "Demonstrator values" "ALLOWED_EMAIL_DOMAINS contains *"
configure ANONYMOUS_ACCESS_ENABLED=true
fails "Demonstrator values" "ANONYMOUS_ACCESS_ENABLED lets anyone use the instance without an account."
configure MAX_UPLOAD_ROWS=0
fails "Demonstrator values" "MAX_UPLOAD_ROWS=0 does not limit the rows of an upload."
for name in JWT_SECRET POSTGRES_PASSWORD; do
  configure "$name=$(shipped "$name")"
  fails "Demonstrator values" "$name is a value anyone can read in this repository."
done

# ── Domain ───────────────────────────────────────────────────────────────────
address_options=()
for case in \
  "harmonize.invalid|has no A or AAAA record." \
  "elsewhere.example.org|has the A record 8.8.8.8, but this host's public IPv4 address is $own_address." \
  "stale.example.org|has the AAAA record 2001:4860:4860::8888, but this host's public IPv6 address is" \
  "internal.example.org|has the A record 10.1.2.3, which the internet cannot reach"; do
  domain=${case%%|*}
  configure "DOMAIN=$domain" {APP_BASE_URL,CORS_ORIGINS}="https://$domain"
  fails "Domain" "$domain ${case#*|}"
done
address_options=(--expect-address "$own_address")

# ── Email sender ─────────────────────────────────────────────────────────────
configure RESEND_API_KEY=
fails "Email sender" "RESEND_API_KEY is not set"
configure "RESEND_API_KEY=re_$(openssl rand -hex 12)"
fails "Email sender" "(HTTP 401): API key is invalid"
configure "EMAIL_FROM=MetaHarmonizer <no-reply@unverified.example.org>"
fails "Email sender" "(HTTP 403): The unverified.example.org domain is not verified."
configure "EMAIL_FROM=$(shipped EMAIL_FROM | sed 's/ *#.*//')"
fails "Email sender" "reaches only the owner of the Resend account."
configure
https_proxy=http://127.0.0.1:1 fails "Email sender" "Resend did not answer"

# ── Disk space ───────────────────────────────────────────────────────────────
free=$(df --output=avail -B1 "$docker_root" | tail -1)
sudo fallocate -l "$((free - 30000000000))" "$filler"
fails "Disk space" "GB of free disk space. 35 GB are needed."
sudo rm "$filler"

# ── Docker version: the real answers, with an older version in them ──────────
mkdir "$tmp/bin"
cat >"$tmp/bin/docker" <<EOF
#!/usr/bin/env bash
if [[ \$1 == info ]]; then
  "$docker" "\$@" | jq -c "\$OLDER"
else
  exec "$docker" "\$@"
fi
EOF
chmod +x "$tmp/bin/docker"
older() { PATH=$tmp/bin:$PATH OLDER=$1 fails "Docker version" "$2"; }
older '.ServerVersion = "27.5.1"' "Docker Engine is 27.5.1, but the stack needs 28.0.0 or newer."
older '(.ClientInfo.Plugins[] | select(.Name == "compose")).Version = "v2.20.1"' \
  "Docker Compose is v2.20.1, but the stack needs 2.20.2 or newer."
older '(.ClientInfo.Plugins[] | select(.Name == "buildx")).Version = "v0.16.2"' \
  "Docker Buildx is v0.16.2, but the stack needs 0.17.0 or newer."
DOCKER_HOST=unix://$tmp/no-docker.sock fails "Docker version,Disk space" "Docker Engine does not answer:"

# ── Database and cache ports ─────────────────────────────────────────────────
printf 'services:\n  redis:\n    ports: ["%s:6379:6379"]\n' 10.1.2.3 >"$tmp/ports.yml"
configure "COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml:$tmp/ports.yml"
fails "Database and cache ports" "redis publishes port 6379 on 10.1.2.3, where other hosts can reach it."
configured=("${configured[@]:1}") # without COMPOSE_FILE, Compose loads the development override
configure
fails "Environment variables,Database and cache ports" "postgres publishes port 5432 on 0.0.0.0"

echo
echo "preflight.py passed a correctly configured host and caught every misconfiguration."
