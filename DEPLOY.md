# Self-hosting MetaHarmonizerApp

A provider-neutral runbook to stand up a production instance with Docker
Compose on any Linux VM or compatible container host. The stack is **Postgres +
Redis + API + arq worker + Caddy (serving the built SPA)**. Cloud-specific VM,
DNS, firewall, secret-manager, scheduler, and backup-storage setup stays outside
the application boundary.

All production commands below rely on `COMPOSE_FILE` in the production `.env`
(section 2). Compose reads it from there in every shell, so a bare
`docker compose …` never loads `docker-compose.override.yml`, the development
override. That override exposes the database ports and sets a JWT secret anyone
can read in this repository; the API refuses that secret on an https deployment.

## 1. Requirements

- A Linux host, x86-64 or ARM64, with **2+ CPU cores** and **~8 GB RAM**. The
  embedding models load into RAM and run on CPU — no GPU required.
- **35 GB of free disk space** where Docker keeps its data: `/var/lib/docker`
  and, on new installs of Docker 29 or later, `/var/lib/containerd`. If these are
  on different disks, each needs that much. A first install uses up to 23 GB,
  while it imports the knowledge base, and 13 GB once it is done. A later
  knowledge-base update uses up to 33 GB.
- These versions or newer. [Docker's own packages](https://docs.docker.com/engine/install/)
  install all three.

  | | Minimum | Why |
  |---|---|---|
  | Docker Engine | 28.0.0 | Older releases can let other machines on your network [reach container ports that are not published](https://docs.docker.com/engine/release-notes/28/#2800). Redis has no password here. |
  | Docker Compose | 2.20.2 | The first with [`depends_on.required`](https://github.com/docker/compose/releases/tag/v2.20.2), which `docker-compose.yml` uses. |
  | Docker Buildx | 0.17.0 | Compose [2.40.2 and newer](https://github.com/docker/compose/releases/tag/v2.40.2) do not build without it. |

- **Git**, and **Python 3.9** or newer, for the scripts this guide runs on the host.
- A domain name whose DNS records you can change. Caddy gets its certificate
  automatically.

## 2. Get the code + configure

```bash
git clone https://github.com/sehyunohlab/MetaHarmonizerApp.git
cd MetaHarmonizerApp
cp .env.example .env
chmod 600 .env
```

Edit `.env` — at minimum set these for production:

| Variable                                  | Set to                                                                                |
| ----------------------------------------- | ------------------------------------------------------------------------------------- |
| `COMPOSE_FILE`                            | `docker-compose.yml:docker-compose.prod.yml` (add `:docker-compose.external-db.yml` for a managed database) |
| `DOMAIN`                                  | the host name people will open, without `https://` (e.g. `harmonize.example.org`)     |
| `ACME_EMAIL`                              | a mailbox you read, for the certificate account. Let's Encrypt refuses `example.org` addresses |
| `JWT_SECRET`                              | a random secret: `openssl rand -hex 32`                                               |
| `POSTGRES_PASSWORD`                       | another one from `openssl rand -hex 32`. Use only letters and digits: it becomes part of a connection URL |
| `JOB_MODE`                                | `queue` (so the worker runs harmonizations)                                           |
| `ALLOWED_EMAIL_DOMAINS`                   | your org's email domain(s), comma-separated                                           |
| `CORS_ORIGINS` / `APP_BASE_URL`           | your public URL (e.g. `https://harmonize.example.org`)                                |
| `HF_HUB_OFFLINE` / `TRANSFORMERS_OFFLINE` | `1` (load models from the seeded cache)                                               |
| `RESEND_API_KEY`                          | a sending key from [Resend](https://resend.com). Everyone except the accounts you create yourself must confirm their address by email before they can sign in (section 7) |
| `EMAIL_FROM`                              | a sender at a domain you verified in Resend, e.g. `MetaHarmonizer <no-reply@harmonize.example.org>`. The shipped `onboarding@resend.dev` reaches only the owner of the Resend account |

Every Compose command below stops with an error until `DOMAIN` and `ACME_EMAIL`
are set. The container DSNs for Postgres/Redis are set by compose — you do
**not** edit `DATABASE_URL`/`REDIS_URL` for the Docker path.

### Decide your exposure before going public

The defaults suit an institution's own instance: nobody gets in without approval,
a study has a size limit, and no data goes to optional outside services.

| Setting | Default | Why | To change it |
|---|---|---|---|
| `ALLOWED_EMAIL_DOMAINS` | empty | An administrator approves every account. | List your email domains, comma-separated. Anyone who confirms an address there is approved automatically. |
| `ANONYMOUS_ACCESS_ENABLED` | `false` | A guest needs no account at all. | Leave it off. Only a public demonstrator can turn it on. |
| `MAX_UPLOAD_ROWS` | `2000` | On the smallest supported host, two studies of this size at once took about half of the 15 minutes a run may take. | Set the most rows one study may have. The [measurements](docs/row-limit-report-2027-01-01.md) show when more is safe. |
| `MAX_UPLOAD_MB` | `50` | A larger request is refused before it is read. | Lower it if your tables are small. If you raise it, keep Caddy's `MAX_REQUEST_BODY` (default `60MB`) above it plus 1 MiB. |
| `SENTRY_DSN` | not set | Error reports would go to an outside service. | Set the DSN of your Sentry project. |
| `GEMINI_API_KEY` | not set | For each column that is hard to match, its name and up to ten of its values would go to Google. | Set a Gemini API key. |
| `HIBP_CHECK` | `true` | Refuses passwords known from breaches. Only the first five characters of a password's SHA-1 hash go to [Have I Been Pwned](https://haveibeenpwned.com/Passwords). | Set it to `false`. |

The API doesn't start with `*` in `ALLOWED_EMAIL_DOMAINS` or with guest access on;
`docker compose logs api` names the setting and the fix. Both need
`DEPLOYMENT_PROFILE=demo`, which is for a public demonstrator only. Its settings
are in `.env.public.example`.

Nobody can sign up until you have created the first administrator (section 6).

To change a setting, edit `.env` and run `docker compose up -d`.

Three further limits have defaults you can override the same way: three active
studies per account (`JOB_MAX_ACTIVE_PER_USER`), 20 runs per account in any
rolling 24 hours (`JOB_QUOTA_PER_USER`, `JOB_QUOTA_WINDOW_HOURS`), and a global
queue cap of 200 (`JOB_MAX_QUEUE_DEPTH`). They bound accidental load.
They do not stop someone who can register more accounts, which is why
`ALLOWED_EMAIL_DOMAINS` is the control that matters on a public instance.

You can also change who is approved without editing files:
At 20, all 50 active curators a host is planned for can use their whole run quota
in one day: 1,000 runs, against the 2,700 a day planned for one worker
([scaling plan](docs/scaling-plan.md)). The quota covers every role, and an
accepted run counts even if it is cancelled or its study is deleted. A guest's
quota ends with the guest session, so what bounds all guests together is
`ANONYMOUS_MAX_GLOBAL_ACTIVE_JOBS` (10 at once).

To change the quota, edit `.env` and run `docker compose up -d api`.
`JOB_QUOTA_PER_USER=0` turns it off, which suits `AUTH_MODE=none`, where everyone
shares one account. Any other value must be at least 2, because the check that
ends every deployment submits two runs from one account.

Registration can also be closed later without editing files:

```bash
scripts/registration_mode.sh open --domains "example.org,partner.org"
scripts/registration_mode.sh close    # an administrator approves everyone
scripts/registration_mode.sh status
```

### Using a managed database instead of the bundled Postgres

The bundled `postgres` service is convenient, not required. It shares the host's
fate, so a single-VM deployment has a recovery point only as recent as the last
backup. An institution with managed PostgreSQL — point-in-time recovery,
automated patching, failover — should use it.

Set these two lines in `.env`. The third file leaves the bundled `postgres`
service out. Then continue with section 3; every command stays the same.

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml:docker-compose.external-db.yml
EXTERNAL_DATABASE_URL=postgresql+asyncpg://user:password@db.example.org:5432/metaharmonizer
```

Write the URL in this form. The API cannot start with a URL copied from a
provider's console if it begins with `postgresql://` or ends with
`?sslmode=require`; use `postgresql+asyncpg://` and `?ssl=require` instead.

No file needs editing. The variable replaces the compose-generated DSN for the
API, worker, and seed services, and the override assigns `postgres` to a profile
that is never enabled so it does not start. Migrations still run on API startup,
so the target database only needs to exist and be reachable, with the role able
to create tables.

PostgreSQL 17 is the newest version you can use. The image's `pg_dump` is version
17 and refuses newer servers, so neither a backup nor an upgrade would work.

This path is exercised in CI: the `External Database Deployment` job boots the
stack against a separate database, asserts the bundled Postgres never starts,
checks that migrations created the schema, and logs in.

Everything else is unchanged: backups in section 9 apply to whichever database
is configured, though a managed service will have its own snapshot facility that
is usually preferable.

### Check the configuration

**Required before the first deployment.** First create the DNS records for
`DOMAIN` and verify your sender's domain in Resend (section 7). Then run this on
the host, as the user who will run Docker:

```bash
python3 scripts/preflight.py
```

It changes nothing on the host. It checks the Docker versions and disk space from
section 1, the values in `.env`, that none of them is a demonstrator value or a
secret published in this repository, that every DNS record of `DOMAIN` leads to
this host, that Resend sends from `EMAIL_FROM`, and that no database or cache port
is open to other machines.

For everything that is wrong it prints the problem and the fix, and it exits with
status 1. Do not continue with section 3 until it prints `This host is ready` and
exits with 0.

- **The email check sends one message** from `EMAIL_FROM` to Resend's test address,
  `delivered@resend.dev`. It counts towards your sending quota.
- **Behind a load balancer or reverse proxy**, `DOMAIN` leads there and not to this
  host. Name each address it should have: `--expect-address 203.0.113.7`.
- **Without email**, only the accounts you create yourself can sign in. If that is
  what you want, add `--no-email`.

## 3. Obtain the published offline bundle

Normal deployments **do not build ontologies or embeddings**. The release URL
and SHA-256 in `.env.example` point at the prebuilt `kb-latest` asset. Keep those
values in `.env`; the importer downloads the bundle when no local copy exists
and rejects any checksum mismatch.

### Build a bundle yourself

Only maintainers need this. It takes several hours on a Linux machine (x86-64 or
ARM64) with internet access, Python 3.12 and its `venv` module
(`sudo apt install python3.12-venv` on Ubuntu). From the repository root, in this
order:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
bash scripts/install_backend_cpu.sh
export HF_HUB_OFFLINE=0 TRANSFORMERS_OFFLINE=0
cd backend
python -m scripts.build_kb
python -m scripts.build_kb --fields
python -m scripts.warm_schema_cache
python -m scripts.package_kb -o ../kb/kb_offline_bundle.tar.gz
```

`install_backend_cpu.sh` installs the backend's Python dependencies, including
MetaHarmonizer, FAISS and the CPU build of PyTorch. `pip install -r
requirements.txt` on its own also downloads several gigabytes of GPU packages
that nothing here uses.

The `export` line lets the build download the embedding models. The engine also
reads a `.env` in the repository root, and section 2's turns downloads off.

`build_kb --fields` adds the per-field corpora the target schemas' data
dictionaries name (for example every NCIt *Disease or Disorder* term for the
lab's disease fields); it fails if any of them cannot be built.
`package_kb` fails unless all three required ontology corpora, their FAISS
indexes and ID sidecars, the engine database, both embedding models, and the
warmed schema cache exist. Use `--allow-incomplete` only for an explicitly
development-only artifact. The maintained quarterly build, resumable checkpoint,
quality comparison, release upload, and checksum PR are documented in
`docs/kb-lifecycle.md`.

To install your bundle, create the folder `kb/` in the host's checkout and copy
the bundle to `kb/kb_offline_bundle.tar.gz` before section 4; the importer then
uses it instead of downloading one. If `kb/` already exists, Docker created it and
copying needs `sudo`. Set `KB_BUNDLE_SHA256` in `.env` to the checksum `sha256sum`
prints for the file: studies record that value as the knowledge base that produced
them.

## 4. Seed the KB + models into the stack

```bash
docker compose --profile kb run --rm kb-import
```

The first run also builds the application image. Compose first looks for it in
the public registry and reports `pull access denied`; that is normal, because the
image is built here and never published.

The command installs the KB, corpus CSVs, and models into the shared
`engine_cache`, `corpus_data`, and `hf_cache` volumes so the API/worker load
everything from disk. It ends with `scripts.kb_probe` over every launch ontology
and fails if any required asset is absent. If it stops, correct the cause it
reports and run it again; it replaces what an earlier run installed. API
readiness and upload admission repeat the same completeness contract, so the
first user task can never start an on-demand ontology build.

## 5. Start the stack

```bash
docker compose up -d --wait api worker
docker compose exec api curl -sS http://localhost:8000/readyz
```

This starts Postgres, Redis, the API and the worker, and waits until they are
healthy. Migrations run automatically on API start (`alembic upgrade head`). The
public web server starts only in section 7, so nobody can reach the site before
it has an administrator.

If a service does not become healthy, `docker compose logs api worker` shows the
reason. `/readyz` names the part that is not ready. If that is `ontology_kb`,
repeat section 4.

## 6. Create the first admin

Use your own address: password resets and approval requests go there. Use a
strong password of your own: on an https deployment the seed refuses the
passwords published in this repository. Typing it at the prompt keeps it out of
your shell history:

```bash
read -rsp 'First admin password: ' SEED_PASSWORD && echo
SEED_EMAIL=admin@example.org SEED_PASSWORD="$SEED_PASSWORD" \
  docker compose --profile seed run --rm seed
unset SEED_PASSWORD
```

The command never changes an existing account. If you mistyped the password, run
it again with another address.

## 7. TLS / domain

Caddy serves the site on ports 80 and 443 and gets the certificate from Let's
Encrypt, which checks the name by connecting to the host over the internet.
Before you start Caddy:

1. **DNS.** Create an A record for `DOMAIN` with the host's public IPv4 address.
   Create an AAAA record only if the host answers on that IPv6 address: Let's
   Encrypt tries it first. If your domain has CAA records, allow
   `letsencrypt.org`.
2. **Firewall.** Allow inbound TCP 80 and 443 from everywhere, both at the cloud
   provider and on the host, and outbound TCP 443. Let's Encrypt does not publish
   the addresses it connects from. Leave the ports open afterwards, because
   renewals need them.
3. **Host name.** Use a name of its own for the site, not your main domain. The
   site tells browsers to use only HTTPS for this name and every name below it
   for a year.

Check the record from a computer outside your network. Every address in the
answer must be one of this host's:

```bash
nslookup harmonize.example.org
```

Then start the web server and follow its log:

```bash
docker compose up -d
docker compose logs -f caddy
```

The certificate is in place when the log says `certificate obtained
successfully`. Log in at your domain, upload a CSV, and run a harmonization to
confirm the engine loads offline.

A site that only your own network can reach cannot get this certificate. It
needs one from your institution and a Caddy configuration that loads it
([`tls` directive](https://caddyserver.com/docs/caddyfile/directives/tls)), which
this repository does not include.

### If the certificate is not issued

Caddy logs `could not get certificate from issuer` with the reason. When Let's
Encrypt fails, Caddy also tries ZeroSSL, so read the line whose `issuer` contains
`letsencrypt.org`:

| The log says | Do this |
|---|---|
| `NXDOMAIN` or `no valid A records found` | Create the A record with the host's public address, not a private one such as `10.0.0.5`, and wait until `nslookup` shows it. |
| `Timeout during connect` or `Connection refused` | Open ports 80 and 443 at the provider and on the host. Correct or remove an AAAA record the host does not answer on. |
| `Invalid response`, `unauthorized` or `no application protocol` | Another server answers for this name. Point the record at this host, and let nothing else answer on its ports 80 and 443. |
| `CAA record` … `prevents issuance` | Add a CAA record that allows `letsencrypt.org`. |
| `invalidContact` | Set `ACME_EMAIL` to a real mailbox and run `docker compose up -d`. |
| `too many failed authorizations` | Wait for the time in the message. |

Correct the cause first, then ask for the certificate again:

```bash
docker compose restart caddy
```

Caddy also tries again by itself, at growing intervals. Do not restart it
repeatedly: Let's Encrypt refuses a name after five failed checks in an hour, and
each start can use two. Keep the `caddy_data` volume, which holds the
certificate: Let's Encrypt issues at most five for the same name in seven days
([rate limits](https://letsencrypt.org/docs/rate-limits/)).

### Email

People who register can sign in only after they open the link in a confirmation
email. An administrator's approval does not replace it.

1. Add a domain at [resend.com/domains](https://resend.com/domains) and create the
   DNS records it lists.
2. When Resend shows the domain as verified, create an API key with sending
   access.
3. Set `RESEND_API_KEY` and `EMAIL_FROM` in `.env` and run `docker compose up -d`.
4. Ask a colleague to register, and check that the confirmation email arrives.

If it does not arrive, `docker compose logs api` shows the reason:

| The log says | Do this |
|---|---|
| `Email delivery skipped` | Set `RESEND_API_KEY` in `.env` and run `docker compose up -d`. |
| `Resend delivery failed` with `401` | Replace the key: Resend does not accept it. |
| `Resend delivery failed` with `403` | Use a sender at a domain that Resend shows as verified. |

The missing email is not sent again by itself. Your colleague gets a new one by
trying to sign in and then choosing **Resend verification email**.

Without a Resend account, create each account with the command in section 6 and
add `SEED_ROLE=curator` before `SEED_PASSWORD`. Those accounts need no
confirmation email.

## 8. Operations

- **Backups:** use the encrypted R2 backup tooling in Section 9. A volume
  snapshot alone is not an off-host backup.
- **Labeled-data export:** admins pull the confirmed-mapping corpus live from
  `GET /api/v1/export/labeled`.
- **Logs:** `docker compose logs -f api worker`. Set `SENTRY_DSN` for error tracking.
- **Application upgrades:** deploy an exact merged revision with the
  backup-first, preflighted command below; merging a pull request does not
  automatically change production.
- **Scale throughput:** `docker compose up -d --scale worker=N`.

### Automatic KB rollout

After the hosted KB refresh passes its superset and accuracy gates, it publishes
the bundle in a release of its own, `kb-<first 12 characters of its checksum>`,
in parts under GitHub's 2 GiB asset limit
(`kb_offline_bundle.tar.gz.part00`, `.part01`, …, listed in order by
`kb_offline_bundle.tar.gz.parts`) with `kb_offline_bundle.sha256`, the whole
bundle's checksum, and opens a PR that bumps `KB_BUNDLE_SHA256` in
`.env.example`. The importer and the rollout below join the parts and verify the
joined bundle against `KB_BUNDLE_SHA256`; a release with a single
`kb_offline_bundle.tar.gz` still works.
Production can look for a new bundle hourly without storing an SSH key in GitHub:

```bash
sudo cp deploy/systemd/metaharmonizer-kb-update.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now metaharmonizer-kb-update.timer
systemctl list-timers metaharmonizer-kb-update.timer
```

The updater installs only the bundle whose checksum is merged on `main`: it
fetches `origin/main` and reads `KB_BUNDLE_SHA256` from its `.env.example`, never
the checksum published next to the bundle. A newer bundle, such as a
refresh whose checksum PR is still open, is ignored until that PR is merged; the
refresh then reaches production within the hour. A maintainer opening that PR
confirms it and it merges itself once the checks pass
([release process](docs/release-process.md#automation-pull-requests)), so
review it as a production KB release before opening it. If the release that
checksum names is missing or holds another bundle, the run fails without
downloading or
changing anything. Otherwise the updater verifies the bundle against that
value, seeds SHA-specific staging volumes, runs an offline KB probe, switches
API/worker to those volumes, waits for health, verifies the current ontology
snapshot SHA, and restores the previous volumes automatically if validation
fails or the run is interrupted mid-switch. It records a bundle that failed
validation in `failed.sha256` under its state directory and does not download
it again: later runs fail with that reason until `main` pins another bundle
(`KB_DEPLOY_FORCE=1` retries it). It keeps two successful KB volume sets by
default.

Check without downloading/importing the bundle:

```bash
KB_DEPLOY_DRY_RUN=1 ./scripts/deploy_kb_bundle.sh
```

Run immediately instead of waiting for the timer:

```bash
sudo systemctl start metaharmonizer-kb-update.service
journalctl -u metaharmonizer-kb-update.service -n 100 --no-pager
```

### Production checks and growth reports

Install the five-minute health/threshold check and daily capacity report:

```bash
sudo cp deploy/systemd/metaharmonizer-ops-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now metaharmonizer-ops-check.timer
sudo systemctl enable --now metaharmonizer-ops-report.timer
```

Reports are written under
`~/.local/state/metaharmonizer/operations/`. Alert delivery and authenticated
5xx monitoring use the host-only configuration described in
`docs/production-operations.md`; the timers remain useful without provider
credentials and explicitly report unconfigured delivery/backup dependencies.

### Application release

For routine code or dependency releases, use the exact-revision deployment
command rather than an ad hoc `git pull`/Compose sequence. Before its first use,
record the independently verified live revision once without changing that
checkout:

```bash
git fetch --all --tags --prune
LIVE=<known-currently-deployed-40-character-commit>
test "$(git rev-parse HEAD)" = "$LIVE"
git show origin/main:scripts/deploy_revision.sh > /tmp/deploy_revision.sh
chmod 700 /tmp/deploy_revision.sh
DEPLOY_BASE_URL=https://harmonize.example.org \
DEPLOY_REPO_ROOT="$PWD" \
  /tmp/deploy_revision.sh --record-current "$LIVE"
rm /tmp/deploy_revision.sh
git show origin/main:deploy/systemd/metaharmonizer-kb-update.service \
  > /tmp/metaharmonizer-kb-update.service
sudo install -m 0644 /tmp/metaharmonizer-kb-update.service /etc/systemd/system/
rm /tmp/metaharmonizer-kb-update.service
sudo systemctl daemon-reload
```

Then use the protected `main` head:

```bash
git fetch --all --tags --prune
TARGET=$(git rev-parse origin/main)
DEPLOY_TOOL="$HOME/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh"
DEPLOY_BASE_URL=https://harmonize.example.org \
DEPLOY_REPO_ROOT="$PWD" \
DEPLOY_DRY_RUN=1 \
  "$DEPLOY_TOOL" "$TARGET"
DEPLOY_BASE_URL=https://harmonize.example.org \
DEPLOY_REPO_ROOT="$PWD" \
  "$DEPLOY_TOOL" "$TARGET"
```

It verifies durable live commit/image/database state, shares a lock with the KB
updater, verifies the encrypted backup, stops application services before
changing tracked runtime inputs, builds revision-labeled images, rejects
unreviewed schema changes, preflights dependencies and the engine, runs the
authenticated production audit, and restores the previous checkout and images
after a command failure or termination signal. The developer, reviewer, and
operator responsibilities and the special procedures for migrations,
configuration, KB updates, and rollback are in
[`docs/release-process.md`](docs/release-process.md).

### Application rollback

Use an exact tested Git revision, not a moving branch name. The rollback command
uses the same state-aware, backup-first engine as a forward release. The
immediately previous release uses its retained exact image IDs; other targets
must support revision-labeled builds. It republishes the SPA, recreates
API/worker/Caddy, runs the production audit, and updates the deployment record.
If validation fails, it restores the revision that was running when the command
started.

```bash
git fetch --all --tags --prune
DEPLOY_TOOL="$HOME/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh"
DEPLOY_BASE_URL=https://harmonize.example.org \
DEPLOY_REPO_ROOT="$PWD" \
DEPLOY_DRY_RUN=1 \
  "$DEPLOY_TOOL" --rollback <previous-tested-commit>
```

Run once with `DEPLOY_DRY_RUN=1` to verify the target and live migration are
compatible without switching revisions. Remove it to execute the rollback.

Rollback never downgrades PostgreSQL automatically. It proceeds only when the
target revision contains the live Alembic head. If the target predates the live
schema, the command aborts before changing source or containers. For that case:

1. Create and verify an encrypted backup.
2. Review every intervening migration downgrade for data loss.
3. Stop application writes.
4. Run the explicit Alembic downgrade from the newer source revision.
5. Run the application rollback and repeat health, login, and critical workflow checks.

Additive schema changes may be backward-compatible, but the presence check is
deliberately stricter: rollback evidence must establish compatibility rather
than infer it. Never use `git reset --hard`, delete persistent volumes, or
restore a production database merely to roll back application code.

## 9. Encrypted backups to S3-compatible storage

A backup is two objects with the same timestamp: a PostgreSQL dump
(`….dump.enc`) and an archive of the files its rows refer to
(`….files.tar.gz.enc`), which are the uploads, the admin-uploaded schema versions
and the alias dictionary. Without its upload a restored study cannot be exported.
The knowledge base is not included, because it is installed again from its
release. A managed database's own snapshots don't contain these files either.

Backups use a dedicated S3-compatible bucket and credentials, separate from
application object storage. Cloudflare R2 is the current target, but AWS S3,
MinIO, and compatible institutional storage use the same endpoint/bucket/key
interface. Both objects are encrypted on the host with AES-256-GCM before upload.
The default retention policy keeps every backup from the last 72 hours plus the
newest 7 daily, 4 weekly, and 12 monthly restore points, so the backup a
same-day rollback takes never replaces the one its deployment took first. The two
objects of a backup are kept and deleted together.

With `OBJECT_STORE_URL=s3://…`, uploads are in that bucket and **not** in these
backups, which then hold only the schema files. Protect that bucket at its
provider with versioning or replication, or copy it to another account on a
schedule, for example with [rclone](https://rclone.org/s3/). A bucket lock is no
substitute, because it also stops the application from deleting a study's file.

Generate the encryption key once:

```bash
mkdir -p ~/.config/metaharmonizer
docker compose run --rm \
  --user "$(id -u):$(id -g)" \
  -v "$HOME/.config/metaharmonizer:/keys" \
  api python -m scripts.backup_postgres keygen --key-file /keys/backup.key
chmod 600 ~/.config/metaharmonizer/backup.key
sudo chown 1000:1000 ~/.config/metaharmonizer/backup.key
```

The application image runs as UID/GID 1000. The final ownership is required so
the non-root one-shot backup container can read the mode-0600 key. Never loosen
the key to group/world-readable permissions.

No backup can be read without this key, and so far this host has the only copy.
[Put one in custody](docs/host-recovery.md#put-the-key-in-custody) now.

Put `BACKUP_R2_ENDPOINT`, `BACKUP_R2_BUCKET`,
`BACKUP_R2_ACCESS_KEY_ID`, and `BACKUP_R2_SECRET_ACCESS_KEY` in the production
`.env`. Run and verify one backup manually before enabling the timer:

```bash
docker compose run --rm \
  -v "$HOME/.config/metaharmonizer/backup.key:/run/secrets/metaharmonizer-backup.key:ro" \
  api python -m scripts.backup_postgres backup
```

It prints an `uploaded s3://…` line for each of the two objects. If either part
fails, the whole run fails and deletes no older backup. Each backup is a full,
compressed copy, and about 25 are kept. A run needs free disk space for about
twice the size of its larger object.

Schedule the same one-shot backup command with the host's scheduler only after
the manual backup and clean restore drill succeed. The repository provides an
optional systemd adapter for Linux VMs. Adapt the units to your user and folder
as section 8 describes, then install this one:

```bash
sudo cp deploy/systemd/metaharmonizer-backup.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now metaharmonizer-backup.timer
systemctl list-timers metaharmonizer-backup.timer
```

Restore into a newly created, non-production database first:

```bash
docker compose exec postgres createdb -U mh metaharmonizer_restore_test
docker compose run --rm \
  -v "$HOME/.config/metaharmonizer/backup.key:/run/secrets/metaharmonizer-backup.key:ro" \
  api python -m scripts.backup_postgres restore \
    --target-database-name metaharmonizer_restore_test
```

Then point a temporary API container at that database and run `/healthz` plus
the production audit. Never use `--allow-production` during a restore drill.

The same command with `list` in place of `restore …` shows every backup, newest
first. `restore` takes the newest; to restore an earlier one, such as the backup
a deployment took before it changed anything, pass the first word of its line as
`--object-key`. `restore` changes only the database. `restore-files` brings a
backup's files back and keeps every file that is already there, and `verify`
checks that no file the database refers to is missing.

If the host itself is lost, follow [Recover from a lost host](docs/host-recovery.md).
It also covers key rotation and the recovery test.

For Kubernetes, Nomad, or a managed scheduler, run the same Compose/API command
as a scheduled job with the API's three data volumes (`uploads`,
`schema_versions`, `schema_aliases`), and mount the encryption key from that
platform's secret store. The backup fails if one of the volumes is not mounted.
The backup format and restore CLI are platform-independent.

## 10. cBioPortal validation gate

Before loading a study into cBioPortal, the export runs the LinkML vocabulary
gate. To also run cBioPortal's own `validateData.py`, point the integration test
at it: `CBIO_VALIDATE_DATA=/path/to/validateData.py pytest backend/tests/integration/test_validate_data_gate.py`.
The script ships in the official `cbioportal/cbioportal` image under
`/core/scripts/importer`; CI's *Validate a generated study* step fetches just that
scripts layer by digest.
