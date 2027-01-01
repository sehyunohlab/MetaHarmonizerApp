#!/usr/bin/env bash
# Managed databases: which server versions the shipped pg_dump can back up.
set -uo pipefail
source scratch/lib.sh
write_env
docker compose build --quiet api >/dev/null 2>&1
docker compose run --rm -T --no-deps --entrypoint pg_dump api --version 2>/dev/null
KEYS=$HOME/.config/metaharmonizer; mkdir -p "$KEYS"
docker compose run --rm -T --no-deps --user "$(id -u):$(id -g)" -v "$KEYS:/keys" api python -m scripts.backup_postgres keygen --key-file /keys/backup.key 2>/dev/null
sudo chown 1000:1000 "$KEYS/backup.key"; SECRET=$(openssl rand -hex 24); mkdir -p "$RUNNER_TEMP/storage/backups"
docker run -d --name storage -p 7070:7070 -v "$RUNNER_TEMP/storage:/storage" -e ROOT_ACCESS_KEY=test-backup -e ROOT_SECRET_KEY="$SECRET" versity/versitygw:v1.12.0 posix /storage >/dev/null 2>&1
set_env BACKUP_R2_ENDPOINT "http://$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}'):7070"; set_env BACKUP_R2_BUCKET backups; set_env BACKUP_R2_ACCESS_KEY_ID test-backup; set_env BACKUP_R2_SECRET_ACCESS_KEY "$SECRET"
set_env COMPOSE_FILE docker-compose.yml:docker-compose.prod.yml:docker-compose.external-db.yml
docker compose up -d --wait redis >/dev/null 2>&1
for v in 16 17 18 19; do
  head_ "PostgreSQL $v"
  docker run -d --name "pg$v" --network metaharmonizer_default -e POSTGRES_PASSWORD=x -e POSTGRES_USER=mh -e POSTGRES_DB=metaharmonizer "postgres:$v-alpine" >/dev/null 2>&1 || { echo "no such image"; continue; }
  sleep 9; set_env EXTERNAL_DATABASE_URL "postgresql+asyncpg://mh:x@pg$v:5432/metaharmonizer"
  docker compose up -d --wait api worker >/dev/null 2>&1; echo "stack: exit $?"
  docker compose run --rm -T -v "$KEYS/backup.key:/run/secrets/metaharmonizer-backup.key:ro" api python -m scripts.backup_postgres backup 2>&1 | grep -E 'pg_dump|uploaded|version|^error' | cut -c1-200; docker rm -f "pg$v" >/dev/null
done
head_ "wrong URL forms"
docker run -d --name pg17 --network metaharmonizer_default -e POSTGRES_PASSWORD=x -e POSTGRES_USER=mh -e POSTGRES_DB=metaharmonizer postgres:17-alpine >/dev/null 2>&1; sleep 8
for u in 'postgresql://mh:x@pg17:5432/metaharmonizer' 'postgres://mh:x@pg17:5432/metaharmonizer' 'postgresql+asyncpg://mh:x@pg17:5432/metaharmonizer?sslmode=require' 'postgresql+asyncpg://mh:x@pg17:5432/metaharmonizer?ssl=require' 'postgresql+asyncpg://mh:wrong@pg17:5432/metaharmonizer' 'postgresql+asyncpg://mh:x@nohost:5432/metaharmonizer' 'postgresql+asyncpg://mh:x@pg17:5432/nodb' 'postgresql+asyncpg://mh:x@pg17:5432/metaharmonizer'; do
  set_env EXTERNAL_DATABASE_URL "$u"; echo "### $u"; docker compose up -d --wait api 2>&1 | tail -1; docker compose logs --no-log-prefix --tail 4 api | grep -vE '^\s|Background|^$|INFO' | tail -2 | cut -c1-250
done
head_ "failed units"
sh_ "systemctl list-units --failed 'metaharmonizer-*' --no-pager"