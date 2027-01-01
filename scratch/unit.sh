#!/usr/bin/env bash
# The fix branch's own tests, and mutations each of which a test must catch.
set -uo pipefail
source scratch/lib.sh
write_env
docker compose build --quiet api >/dev/null 2>&1
docker network create t >/dev/null; JWT_SECRET=$(secret); export JWT_SECRET
docker run -d --name pg --network t -e POSTGRES_USER=mh -e POSTGRES_PASSWORD=mh_dev_password -e POSTGRES_DB=metaharmonizer postgres:16-alpine >/dev/null
docker run -d --name rd --network t redis:7-alpine >/dev/null
printf 'FROM metaharmonizer-api\nUSER root\nCOPY backend/requirements-dev.txt /tmp/dev.txt\nRUN pip install -q -r /tmp/dev.txt\n' > /tmp/Dockerfile.test
docker build -q -t test -f /tmp/Dockerfile.test . >/dev/null
tests() { # tests DIR [pytest args]
  local d=$1; shift
  docker run --rm --network t --entrypoint "" -v "$d:/src" -w /src -e DATABASE_URL=postgresql+asyncpg://mh:mh_dev_password@pg:5432/metaharmonizer -e REDIS_URL=redis://rd:6379/0 -e JWT_SECRET -e ENGINE_IMPL=mock test python -m pytest -q -p no:cacheprovider "$@" 2>&1 | tail -12
}
head_ "the auth and seed tests"; tests "$PWD/backend" tests/contract/test_auth.py tests/unit/test_code_scanning_alerts.py
mutate() { # mutate NAME FILE OLD NEW
  rm -rf /tmp/m; cp -r backend /tmp/m
  OLD=$3 NEW=$4 python3 - "/tmp/m/$2" <<'PY' || return
import os, sys
p = sys.argv[1]; t = open(p).read(); o = os.environ["OLD"]; n = os.environ["NEW"]
assert t.count(o) == 1, f"{t.count(o)} matches"
open(p, "w").write(t.replace(o, n))
PY
  printf '\n--- mutation: %s\n' "$1"; tests /tmp/m tests/contract/test_auth.py -k 'seeding or fails_closed' | grep -E '^FAILED|passed|failed' | cut -c1-170
}
A=app/routers/auth.py S=scripts/seed_account.py
mutate "outage answers 'locked' again" $A $'raise ServiceUnavailableError(\n            "Sign-in is temporarily unavailable. Please retry shortly."\n        ) from exc' 'return False'
mutate "outage lets people in" $A $'raise ServiceUnavailableError(\n            "Sign-in is temporarily unavailable. Please retry shortly."\n        ) from exc' 'return True'
mutate "not approved" $S 'existing.email_verified = existing.approved = True' 'existing.email_verified = True'
mutate "not verified" $S 'existing.email_verified = existing.approved = True' 'existing.approved = True'
mutate "role changed" $S 'existing.email_verified = existing.approved = True' 'existing.email_verified = existing.approved = True; existing.role = role or existing.role'
mutate "password changed" $S 'existing.email_verified = existing.approved = True' 'existing.email_verified = existing.approved = True; existing.password_hash = hash_password(password) if password else existing.password_hash'
mutate "not saved" $S $'existing.email_verified = existing.approved = True\n            await db.commit()' 'existing.email_verified = existing.approved = True'
mutate "password always needed" $S $'        parser.error("set SEED_EMAIL or pass --email")\n' $'        parser.error("set SEED_EMAIL or pass --email")\n    if not args.password:\n        parser.error("set SEED_PASSWORD or pass --password")\n'
mutate "a mistyped address creates an account" $S $'        if not password:\n            raise SystemExit(' $'        password = password or "x"\n        if not password:\n            raise SystemExit('