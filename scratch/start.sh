#!/usr/bin/env bash
# What an operator sees when a command or a container does not start.
set -uo pipefail
source scratch/lib.sh
if [[ "${DOCKER:-}" == newest ]]; then
  curl -fsSL https://get.docker.com | sudo sh >/dev/null 2>&1
  sudo systemctl restart docker
fi
docker version --format 'engine {{.Server.Version}}'; docker compose version --short
head_ "1. a required variable is missing"
cp .env.example .env; set_env COMPOSE_FILE docker-compose.yml:docker-compose.prod.yml
show docker compose ps
show docker compose --profile kb run --rm kb-import
set_env DOMAIN harmonize.example.org
show docker compose ps
write_env
show docker compose ps

head_ "2. the image does not exist yet"
show docker compose run --rm --no-deps worker true
sh_ 'docker compose up -d worker'
sh_ 'docker compose up -d --wait api worker'
show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
sh_ 'docker image ls --format "{{.Repository}}" | sort'
docker compose down >/dev/null 2>&1
echo "--- and with up -d of everything on a host without images"
docker image rm metaharmonizer-api metaharmonizer-web >/dev/null 2>&1
sh_ 'docker compose up -d'
docker compose down >/dev/null 2>&1

head_ "3. settings the application refuses"
docker compose build --quiet api >/dev/null 2>&1
try_setting() { # NAME VALUE
  head_ "3. $1=$2"
  cp .env /tmp/env.good; set_env "$1" "$2"
  sh_ 'timeout 150 docker compose up -d --wait api worker'
  show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' api worker
  sh_ 'docker compose logs --no-log-prefix --tail 12 api'
  sh_ 'docker compose logs --no-log-prefix --tail 400 api worker | grep -A3 "validation error" | sort | uniq -c | sort -rn | head -8'
  cp /tmp/env.good .env
  sh_ 'docker compose up -d --wait api worker'
}
try_setting JWT_SECRET change-me-in-prod-min-32-bytes-long-string
try_setting JWT_SECRET short
try_setting ALLOWED_EMAIL_DOMAINS '*'
try_setting ANONYMOUS_ACCESS_ENABLED true
try_setting AUTH_MODE none
try_setting MAX_UPLOAD_MB fifty
try_setting JOB_HARD_TIMEOUT_SEC 60

head_ "4. a port is taken by another web server"
sudo apt-get update -qq >/dev/null 2>&1; sudo apt-get install -y -qq nginx >/dev/null 2>&1; sudo systemctl start nginx
curl -sI http://localhost/ | head -2
sh_ 'docker compose up -d'
show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
sh_ "sudo ss -ltnp 'sport = :80 or sport = :443'"
sh_ 'sudo systemctl disable --now nginx'
sh_ 'docker compose up -d'
show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
echo "--- the port is taken by another container"
docker compose stop caddy >/dev/null 2>&1; docker run -d --name other -p 80:80 nginx:alpine >/dev/null 2>&1
sh_ 'docker compose up -d'
sh_ "sudo ss -ltnp 'sport = :80 or sport = :443'"
sh_ 'docker ps --filter publish=80'
docker rm -f other >/dev/null 2>&1

head_ "5. POSTGRES_PASSWORD changed after the first start"
cp .env /tmp/env.good; set_env POSTGRES_PASSWORD "$(secret)"
sh_ 'timeout 150 docker compose up -d --wait api worker'
show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
sh_ 'docker compose logs --no-log-prefix --tail 8 api'
sh_ 'docker compose logs --no-log-prefix postgres | tail -6'
echo "--- remedy A: give the database the new password"
sh_ 'docker compose exec -T postgres sh -c '"'"'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v new="$POSTGRES_PASSWORD" -v who="$POSTGRES_USER"'"'"' <<< "ALTER ROLE :\"who\" PASSWORD :'"'"'new'"'"';"'
sh_ 'docker compose up -d --wait api worker'
cp /tmp/env.good .env
echo "--- remedy B after changing it again: put the old value back"
sh_ 'docker compose exec -T postgres psql -U mh -d metaharmonizer -c "select 1" | tail -3'

head_ "6. passwords with special characters"
docker compose down -v >/dev/null 2>&1
for p in 'pa@ss#word/1' 'pa%ss' 'pa$ss$word'; do
  cp /tmp/env.good .env; set_env POSTGRES_PASSWORD "$p"; echo "### POSTGRES_PASSWORD=$p"
  sh_ 'timeout 120 docker compose up -d --wait api worker 2>&1 | tail -4'
  sh_ 'docker compose logs --no-log-prefix --tail 3 api'
  docker compose down -v >/dev/null 2>&1
done
cp /tmp/env.good .env

head_ "7. an older release on a newer database"
docker compose up -d --wait api worker >/dev/null 2>&1
REV=$(docker compose exec -T postgres psql -U mh -d metaharmonizer -Atc 'select version_num from alembic_version'); echo "database is at $REV"
docker compose exec -T postgres psql -U mh -d metaharmonizer -qc "update alembic_version set version_num='abcdef012345'"
docker compose restart api >/dev/null 2>&1; sleep 20
show docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' api worker
sh_ 'docker compose logs --no-log-prefix --tail 6 api'
docker compose exec -T postgres psql -U mh -d metaharmonizer -qc "update alembic_version set version_num='$REV'"
sh_ 'docker compose up -d --wait api worker'

head_ "8. database not reachable: stop it"
docker compose stop postgres >/dev/null 2>&1; sleep 5
sh_ 'docker compose exec -T api curl -sS -w " <HTTP %{http_code}>" http://localhost:8000/readyz'
sh_ 'docker compose exec -T api curl -sS -w " <HTTP %{http_code}>" -X POST -H "Content-Type: application/json" -d "{\"email\":\"a@example.org\",\"password\":\"x\"}" http://localhost:8000/api/v1/auth/login'
sh_ 'docker compose up -d --wait api worker'
sh_ 'docker compose exec -T api curl -sS -w " <HTTP %{http_code}>" http://localhost:8000/readyz'