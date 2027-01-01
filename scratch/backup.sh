#!/usr/bin/env bash
# Backups and restores that fail, and a timer that is not there.
set -uo pipefail
source scratch/lib.sh
write_env
docker compose build --quiet api web >/dev/null 2>&1
docker compose up -d --wait api worker >/dev/null 2>&1
PW=Pw-$(openssl rand -hex 12); account admin@example.org admin "$PW"
KEYS=$HOME/.config/metaharmonizer; SECRET=$(openssl rand -hex 24)
mkdir -p "$RUNNER_TEMP/storage/backups"
docker run -d --name storage -p 7070:7070 -v "$RUNNER_TEMP/storage:/storage" -e ROOT_ACCESS_KEY=test-backup -e ROOT_SECRET_KEY="$SECRET" versity/versitygw:v1.12.0 posix /storage >/dev/null 2>&1
GW=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')
last() { tail -n "${1:-3}" | cut -c1-420; }
bt() { docker compose run --rm -T -v "$KEYS/backup.key:/run/secrets/metaharmonizer-backup.key:ro" api python -m scripts.backup_postgres "$@" 2>&1 | quiet; }
inapi() { docker compose exec -T api curl -sS -m 60 "$@"; }
head_ "1. the key file does not exist"
bt backup | last; ls -ld "$KEYS" "$KEYS"/*
sh_ "sudo rmdir $KEYS/backup.key && ls -la $KEYS"
head_ "2. the guide's keygen, without the chown"
sudo chown -R "$USER" "$KEYS" 2>/dev/null; mkdir -p "$KEYS"
docker compose run --rm -T --user "$(id -u):$(id -g)" -v "$KEYS:/keys" api python -m scripts.backup_postgres keygen --key-file /keys/backup.key 2>&1 | quiet | last
chmod 600 "$KEYS/backup.key"; ls -ln "$KEYS"
bt backup | last
sudo chown 1000:1000 "$KEYS/backup.key"; sudo chmod 644 "$KEYS/backup.key"; echo "--- readable by others"; bt backup | last
sudo chmod 600 "$KEYS/backup.key"; ls -ln "$KEYS"
head_ "3. no storage settings"; bt backup | last
set_env BACKUP_R2_BUCKET backups; bt backup | last 1
set_env BACKUP_R2_ENDPOINT "http://$GW:7070"; bt backup | last 1
set_env BACKUP_R2_ACCESS_KEY_ID test-backup; bt backup | last 1
set_env BACKUP_R2_SECRET_ACCESS_KEY wrong; echo "--- wrong secret"; bt backup | last
set_env BACKUP_R2_ACCESS_KEY_ID nobody; echo "--- unknown key id"; bt backup | last
set_env BACKUP_R2_ACCESS_KEY_ID test-backup; set_env BACKUP_R2_SECRET_ACCESS_KEY "$SECRET"
set_env BACKUP_R2_BUCKET nosuchbucket; echo "--- wrong bucket"; bt backup | last
set_env BACKUP_R2_BUCKET backups; set_env BACKUP_R2_ENDPOINT "http://$GW:7999"; echo "--- nothing listens there"; bt backup | last
set_env BACKUP_R2_ENDPOINT "http://storage.invalid:7070"; echo "--- name does not resolve"; bt backup | last
set_env BACKUP_R2_ENDPOINT "http://$GW:7070"
head_ "4. a good backup"; 
T=$(inapi -X POST -H 'Content-Type: application/json' -d "{\"email\":\"admin@example.org\",\"password\":\"$PW\"}" http://localhost:8000/api/v1/auth/login | jq -r .access_token)
ST=$(inapi -H "Authorization: Bearer $T" -F mode=schema http://localhost:8000/api/v1/samples/cptac_clinical_demo/harmonize | jq -r .study_id); sleep 6
bt backup | last; bt list | last
head_ "5. restores that fail"
echo "--- onto the live database"; bt restore --target-database-name metaharmonizer | last 2
docker compose exec -T postgres createdb -U mh scratch_db
cp -p .env /tmp/env.good
echo "--- wrong key"; sudo cp -p "$KEYS/backup.key" "$KEYS/right.key"; sudo sh -c "openssl rand -base64 32 | tr '+/' '-_' > $KEYS/backup.key"; sudo chown 1000:1000 "$KEYS/backup.key"; sudo chmod 600 "$KEYS/backup.key"
bt fingerprint | last 1; bt restore --target-database-name scratch_db | last 2
echo "--- not a key"; sudo sh -c "echo hello > $KEYS/backup.key"; bt restore --target-database-name scratch_db | last 2
sudo cp -p "$KEYS/right.key" "$KEYS/backup.key"
echo "--- another BACKUP_PREFIX"; set_env BACKUP_PREFIX other/; bt list | last 2; cp /tmp/env.good .env
echo "--- database does not exist"; bt restore --target-database-name nosuchdb | last 3
echo "--- good"; bt restore --target-database-name scratch_db | last 2
echo "--- a damaged object"; F=$(sudo find "$RUNNER_TEMP/storage/backups" -name '*.dump.enc' | sort | tail -1); sudo cp "$F" /tmp/good.enc; sudo sh -c "printf 'X' | dd of='$F' bs=1 seek=5000 conv=notrunc 2>/dev/null"; bt restore --target-database-name scratch_db | last 2; sudo cp /tmp/good.enc "$F"
head_ "6. the files are missing after a restore of only the database"
docker compose exec -T api sh -c "rm -f /app/data/uploads/$ST*"
inapi -H "Authorization: Bearer $T" -w '<HTTP %{http_code}>\n' "http://localhost:8000/api/v1/export/$ST/harmonized"
bt verify | last 6; bt restore-files | last 2; bt verify | last 2
inapi -H "Authorization: Bearer $T" -o /dev/null -w '<HTTP %{http_code}>\n' "http://localhost:8000/api/v1/export/$ST/harmonized"
head_ "7. a restore while the site runs"
( time timeout 120 bash -c "docker compose run --rm -T -v $KEYS/backup.key:/run/secrets/metaharmonizer-backup.key:ro api python -m scripts.backup_postgres restore --target-database-name metaharmonizer --allow-production" ) 2>&1 | quiet | last 8
head_ "8. a managed database that is newer than the image's pg_dump"
docker compose exec -T api pg_dump --version
docker run -d --name pg-next --network metaharmonizer_default -e POSTGRES_PASSWORD=x -e POSTGRES_USER=mh -e POSTGRES_DB=metaharmonizer postgres:19-alpine >/dev/null 2>&1 || docker run -d --name pg-next --network metaharmonizer_default -e POSTGRES_PASSWORD=x -e POSTGRES_USER=mh -e POSTGRES_DB=metaharmonizer postgres:latest >/dev/null 2>&1
sleep 10; docker exec pg-next postgres --version
set_env EXTERNAL_DATABASE_URL 'postgresql+asyncpg://mh:x@pg-next:5432/metaharmonizer'; bt backup | last 3; cp /tmp/env.good .env
head_ "9. the timer"
show systemctl list-timers --all 'metaharmonizer-*' --no-pager
show systemctl status metaharmonizer-backup.timer --no-pager
echo "--- installed exactly as shipped"; id ubuntu
sudo cp deploy/systemd/metaharmonizer-*.service deploy/systemd/metaharmonizer-*.timer /etc/systemd/system/; sudo systemctl daemon-reload
show sudo systemctl start metaharmonizer-backup.service
sh_ 'systemctl status metaharmonizer-backup.service --no-pager | head -12'
sh_ 'journalctl -u metaharmonizer-backup.service -n 6 --no-pager'
id ubuntu >/dev/null 2>&1 || sudo useradd -m ubuntu
echo "--- the user exists, the folder does not"; show sudo systemctl start metaharmonizer-backup.service
sh_ 'journalctl -u metaharmonizer-backup.service -n 4 --no-pager'
sh_ "systemctl --failed --no-pager 'metaharmonizer-*'"
echo "--- adapted to this user and folder"
sudo sed -i "s|/home/ubuntu/metaHarmonizer|$PWD|g; s|/home/ubuntu|$HOME|g; s|^User=.*|User=$USER|" /etc/systemd/system/metaharmonizer-*.service; sudo systemctl daemon-reload
show sudo systemctl start metaharmonizer-backup.service
sh_ 'journalctl -u metaharmonizer-backup.service -n 6 --no-pager | cut -c1-300'
ls -l "$HOME/.local/state/metaharmonizer/backup/"
show sudo systemctl enable --now metaharmonizer-backup.timer
show systemctl list-timers metaharmonizer-backup.timer --no-pager
echo "--- the key is unreadable: how the timer shows it"; sudo chown root:root "$KEYS/backup.key"; sudo chmod 600 "$KEYS/backup.key"
show sudo systemctl start metaharmonizer-backup.service
sh_ 'journalctl -u metaharmonizer-backup.service -n 6 --no-pager | cut -c1-300'