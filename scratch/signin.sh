#!/usr/bin/env bash
# What people see when they cannot sign in.
set -uo pipefail
source scratch/lib.sh
write_env; set_env ALLOWED_EMAIL_DOMAINS example.org
site_up
PW=Pw-$(openssl rand -hex 12)
head_ "1. no administrator yet"
register first@example.org "$PW"
account admin@example.org admin "$PW"
head_ "2. unverified address"
register one@example.org "$PW"
login one@example.org "$PW"
sh_ 'docker compose logs --no-log-prefix --tail 5 api | cut -c1-400'
head_ "3. waiting for approval"
register two@gmail.example "$PW"
docker compose exec -T postgres psql -U mh -d metaharmonizer -qc "update users set email_verified=true where email='two@gmail.example'"
login two@gmail.example "$PW"
T=$(token admin@example.org "$PW"); ID=$(curl -sS $ORIGIN/api/v1/admin/users -H "Authorization: Bearer $T" | jq '.[] | select(.email=="two@gmail.example") | .id')
api POST "/admin/users/$ID/approve" -H "Authorization: Bearer $T"
login two@gmail.example "$PW" | cut -c1-60
head_ "4. locked account"
for i in 1 2 3 4 5 6; do login one@example.org wrong; done
echo "correct password while locked:"; login one@example.org "$PW"
echo "another account:"; login admin@example.org "$PW" | cut -c1-40
sh_ 'docker compose exec -T redis redis-cli --scan --pattern "login:fail:*"'
sh_ 'docker compose exec -T redis redis-cli ttl login:fail:one@example.org'
sh_ 'docker compose exec -T redis redis-cli del login:fail:one@example.org'
login one@example.org "$PW"
head_ "5. Redis is down"
docker compose stop redis >/dev/null 2>&1; sleep 2
login admin@example.org "$PW"
curl -sS $ORIGIN/readyz; echo
sh_ 'docker compose logs --no-log-prefix --since 1m api | cut -c1-500 | tail -8'
docker compose ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
docker compose up -d >/dev/null 2>&1; sleep 15
login admin@example.org "$PW" | cut -c1-40
head_ "6. many people behind one address"
for i in $(seq 1 25); do login admin@example.org "$PW" | tail -1; done | sort | uniq -c
login admin@example.org "$PW"
sh_ 'docker compose logs --no-log-prefix --since 1m api | tail -6 | cut -c1-400'
sh_ 'docker compose exec -T redis redis-cli --scan --pattern "ratelimit:*"'
head_ "7. the administrator forgot the password and gets no email"
sleep 61
api POST /auth/forgot-password -H 'Content-Type: application/json' -d '{"email":"admin@example.org"}'
account admin@example.org admin "new$PW"
account admin2@example.org admin "$PW"
login admin2@example.org "$PW" | cut -c1-40
head_ "8. breached password"
set_env HIBP_CHECK true; docker compose up -d --wait api >/dev/null 2>&1; sleep 3
register three@example.org 'Password123!'
head_ "9. a wrong password, a disabled account"
sleep 61
login nobody@example.org "$PW"
docker compose exec -T postgres psql -U mh -d metaharmonizer -qc "update users set is_active=false where email='two@gmail.example'"
login two@gmail.example "$PW"