# Recover from a lost host

Use this when the server that ran the application is gone, or to prove that you
could do without it. It rebuilds the application on an empty server from the
newest backup and what you keep in custody; nothing comes from the old server.
What happened after that backup is lost. With the daily timer that is normally up
to a day.

CI rehearses the restore on every pull request (*Recover a lost host from its
encrypted backup* in `deploy-smoke.yml`), with a mock engine and no knowledge
base.

## Keep in custody

Custody is a place that survives the loss of every application host and that two
named people can open with multi-factor sign-in: a shared password-manager vault
or a secrets manager. Whoever can open it can read every backup.

| Keep | If it is missing |
|---|---|
| The **backup encryption key**, labelled with its fingerprint | **No backup can ever be read.** Nobody can make this key again |
| Backup storage: endpoint, bucket, and an access key that can only list and **read** that bucket | Create another key in the storage account |
| This instance's settings: `.env` without its secrets and, with a managed database, its host, name and role | Piece them together from other records |

Two people also need access to the accounts for servers, backup storage, the
domain and email. Each uses their own sign-in and second factor, and keeps the
recovery codes **outside** this vault. Otherwise one break-in there could delete
the backups as well as read them.

On Cloudflare R2, make the access key an *account* token with *Object Read only*
on that bucket. A *user* token stops working when its owner leaves the account.
This prints the settings:

```bash
grep -vE '^[[:space:]]*(#|$)|(_SECRET|_PASSWORD|_KEY|_KEY_ID|_DSN|DATABASE_URL|_VOLUME)=|^KB_BUNDLE' .env
```

Don't store the other secrets. The new server gets new ones, and the old ones are
revoked, so that nobody can use what is on the old server's disk:

| Secret | How to replace it | What people notice |
|---|---|---|
| `JWT_SECRET` | Random | Everyone signs in again and guests start over; unused verification and password-reset links stop working. API tokens keep working |
| `POSTGRES_PASSWORD` | Random | Nothing |
| `EXTERNAL_DATABASE_URL`, with a managed database | Set a new password at the provider | Nothing |
| `BACKUP_R2_*` for the new server's own backups | New read-and-write key in the storage account | Nothing |
| `R2_KEY`, `R2_SECRET`, if uploads are in a bucket | New key in the storage account | No uploads or exports until it is set |
| `RESEND_API_KEY` | New key in the email account | No verification or reset emails until it is set |
| `FEDERATION_PRIVATE_KEY`, if you exchange mappings | Random; have your peers replace your old public key with the new one | Peers refuse your exports until they do |
| `GEMINI_API_KEY` | New key in the provider account | No LLM help with the hardest columns until it is set |
| `UMLS_API_KEY` | New key in the provider account | Nothing: only building a knowledge base uses it |
| `SENTRY_DSN` | Copy it from the Sentry project | Nothing |
| Alert webhook (`ops-monitor.env`) | Create a new one and delete the old one | Nothing, but operators get no alerts until it is set |
| Metrics token (`ops-monitor.env`) | Create a new API token and revoke the old one, which the restored database still accepts | Nothing |
| TLS certificate | Caddy requests a new one. [Revoke the old one](https://letsencrypt.org/docs/revoking/) if someone else may have the disk | Nothing |

## Recover

> **For a test,** the real server keeps running. Revoke nothing, leave its DNS
> records alone, and:
>
> - use a new server, with a host name of its own in `DOMAIN`, `APP_BASE_URL` and
>   `CORS_ORIGINS`;
> - with a managed database, create a new, empty one; with `OBJECT_STORE_URL=s3://…`,
>   use a copy of the bucket. Otherwise the test changes the live data;
> - leave `RESEND_API_KEY` empty, so that nobody gets mail from the test;
> - stop after step 9: a test's backups must not land among the real ones. Then
>   destroy the server and its disks, which hold everyone's data and the key.

**1. Open custody.** Have the key, the storage values and the settings at hand.
If the server is really lost, revoke its storage key in the storage account now.
Whoever has its disk could otherwise delete backups or plant one. If that may
already have happened, use only a backup that the storage console shows was
uploaded before the loss.

**2. Install Docker** Engine with the Compose plugin
([instructions](https://docs.docker.com/engine/install/)) on a server that meets
[DEPLOY.md](../DEPLOY.md) section 1, and
[let your user run it](https://docs.docker.com/engine/install/linux-postinstall/).\
*Check:* `docker run --rm hello-world` and `docker compose version` work without
`sudo`.

**3. Check out the release** that was running, with `git switch --detach` and its
tag or commit. If you don't know it, the last command here finds what was on
`main` at a given time: put in when the server was lost. A release can restore any
backup older than itself, because it upgrades the database when it starts. It
cannot run on a newer database.

```bash
git clone https://github.com/sehyunohlab/MetaHarmonizerApp.git
cd MetaHarmonizerApp
git switch --detach "$(git rev-list -1 --first-parent --before='2026-12-31 02:00 UTC' origin/main)"
```

*Check:* `git log -1` shows that release, or a commit from before that time, and
`ls docs/host-recovery.md` finds this page. A release without it, such as v0.2.0,
lacks commands used below: take a newer one.

**4. Configure and build.**

```bash
mkdir -p ~/.config/metaharmonizer
install -m 600 .env.example .env
```

Run the next line on its own, then paste the key at its prompt, which doesn't show
it:

```bash
read -rsp 'Backup key: ' key && printf '%s\n' "$key" | sudo install -m 600 -o 1000 -g 1000 /dev/stdin ~/.config/metaharmonizer/backup.key; unset key
```

Add to the end of `.env`, where the last value of a name counts: the settings and
storage values from custody, and a new `JWT_SECRET` and `POSTGRES_PASSWORD`, each
from `openssl rand -hex 32`. `COMPOSE_FILE` must be among them, or Compose loads
the development override. Keep the database's name and `BACKUP_PREFIX` as they
were, because the backups are stored under them. [DEPLOY.md](../DEPLOY.md) section
2 explains the values. Finish `.env` before you go on, because the next commands
create the database with the password in it.

```bash
SOURCE_COMMIT=$(git rev-parse HEAD) docker compose build api web
backup_tool() {
  docker compose run --rm -T \
    -v "$HOME/.config/metaharmonizer/backup.key:/run/secrets/metaharmonizer-backup.key:ro" \
    api python -m scripts.backup_postgres "$@"
}
backup_tool fingerprint
```

*Check:* it prints the fingerprint on the custody entry.

**5. Import the knowledge base** that this release pins, from that bundle's own
permanent release. Don't use `kb-latest`: it may hold another bundle. A bundle you
built yourself is in no release and no backup: use your own copy, or build it again
([DEPLOY.md](../DEPLOY.md) section 3).

```bash
sha=$(sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-f]{64}).*/\1/p' .env.example)
url=https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-${sha:0:12}/kb_offline_bundle.tar.gz
sed -i "s|^KB_BUNDLE_URL=.*|KB_BUNDLE_URL=$url|" .env
docker compose --profile kb run --rm kb-import
```

*Check:* the last line is `[kb-probe] complete offline KB verified`. If the
download isn't found, this release is older than the permanent bundles: start
again from step 3 with the current `main`.

**6. Restore the database.** List the backups, newest first:

```bash
backup_tool list
```

Choose a line that says `files=yes` and shows the fingerprint from step 4,
normally the first. Put its first word here:

```bash
backup=postgres/metaharmonizer/metaharmonizer-20261231T020000Z.dump.enc
backup_tool restore --allow-production --object-key "$backup"
```

`--allow-production` lets it replace the database that `.env` names. On a new
server that one is empty; never do this on a server in use. A managed database
must exist first. If it survived the server, skip the restore.\
*Check:* the last line starts with `restored s3://`.

**7. Restore the files** of the same backup. This never replaces a file that is
already there, so you can run it again.

```bash
backup_tool restore-files --object-key "$backup"
backup_tool verify
```

*Check:* `verify` counts the users, studies and mappings and ends with
`missing files: 0`. A study whose file it lists as missing can be opened but not
exported. The newest event should be about as recent as the time in the backup's
name. If it is much older than normal use explains, the object may not be the
backup its name claims.

**8. Start.** Point the domain at this server and open ports 80 and 443
([DEPLOY.md](../DEPLOY.md) section 7). Then, with your own address in the first
line:

```bash
site=https://harmonize.example.org
docker compose up -d
curl -fsS --max-time 10 --retry 60 --retry-delay 5 --retry-all-errors "$site/readyz"
```

*Check:* the answer contains `"ready":true`.

**9. Verify** the restored data in a browser: sign in to an existing account with
its usual password, open a study and download its harmonized CSV. Ask a curator to
do it if you have no account. Then let the production audit try everything else:

```bash
docker compose exec -T api python -m scripts.production_audit --origin "$site"
```

*Check:* it prints `AUDIT_OK` and no `AUDIT_FAILED`.

**10. Protect the new server.** Put a storage key that can also write and delete in
`.env`, install the timers and record the deployed commit
([DEPLOY.md](../DEPLOY.md) sections 8 and 9). Take the first backup with the
installed unit: `sudo systemctl start metaharmonizer-backup.service`. Replace and
revoke the other secrets in the table above. If anyone else may have the lost
server's disk, [rotate the backup key](#rotate-the-key).\
*Check:* the first line of `backup_tool list` is that backup, with `files=yes`.

Jobs that were waiting or running are in no backup. Their studies turn to failed
on their own, a waiting one after a day, and their owners upload them again.

## Put the key in custody

Do this as soon as the key exists, before you rely on a backup. Run step 1 in the
checkout on the server, with `backup_tool` from step 4 above.

1. Print the fingerprint with `backup_tool fingerprint`. It identifies the key
   without revealing it.
2. Show the key with `sudo cat ~/.config/metaharmonizer/backup.key` and copy it
   from the terminal straight into a new custody entry named `MetaHarmonizer
   backup key <fingerprint>`. Never send it by chat, email or ticket.
3. Each of the two people opens the entry on their own computer, runs this (on
   Windows with `py` instead of `python3`) and pastes the stored key at the
   `Password:` prompt, which doesn't show it. It must print the fingerprint from
   step 1, which `backup_tool list` also shows for every backup made with this key.

   ```bash
   python3 -c "import base64, getpass, hashlib; print(hashlib.sha256(base64.urlsafe_b64decode(getpass.getpass())).hexdigest()[:16])"
   ```

4. Record the date, the fingerprint and both names.

Repeat step 3 every three months and after each rotation. When someone loses
access to custody, rotate the key and replace the read-only storage key the same
day, because they could have copied both.

## Rotate the key

A backup can be read only with the key that made it, so the old key stays in
custody until its last backup is gone.

1. Create the next key beside the current one. This prints its fingerprint:

   ```bash
   docker compose run --rm --user "$(id -u):$(id -g)" -v "$HOME/.config/metaharmonizer:/keys" \
     api python -m scripts.backup_postgres keygen --key-file /keys/backup-next.key
   ```

2. Copy `backup-next.key`, not `backup.key`, into a new custody entry. Both people
   check it against the fingerprint from step 1, **before** it encrypts anything.
   Check that custody still holds the current key too.
3. Replace the key and take a backup:

   ```bash
   sudo chown 1000:1000 ~/.config/metaharmonizer/backup-next.key
   sudo mv ~/.config/metaharmonizer/backup-next.key ~/.config/metaharmonizer/backup.key
   backup_tool backup
   ```

   *Check:* the first line of `backup_tool list` shows the new fingerprint and
   `files=yes`. Restore that backup into a scratch database
   ([DEPLOY.md](../DEPLOY.md) section 9).
4. Delete the old key from custody only when the list shows no backup from before
   the rotation. Expect that to take about 13 months, because one backup from each
   of 12 months is kept. Go by the dates, not by the fingerprints: a backup from
   before fingerprints were recorded says `key=not-recorded`.

To restore a backup that another key made, mount that key instead; the error
names the fingerprint it needs. If a key may have leaked, replace the storage keys
too, and delete the backups it made once newer ones cover them.

## Recovery test record

Copy this table to `docs/host-recovery-test-YYYY-MM-DD.md` and fill it in. This
repository is public, so leave out the names of studies and users.

| | |
|---|---|
| Date, start and end (UTC) | |
| Carried out by, witnessed by | |
| **Backup used:** bucket, object key and key fingerprint | |
| Custody entry the key came from | |
| **Target environment:** provider, server name, system, CPU, memory, disk | |
| Created on, and how we know that it never held the key before | |
| Release commit, and SHA-256 of its knowledge base | |
| **Restored data,** from `verify`: users, studies, mappings, newest event, missing files | |
| Files restored | |
| Signed in to an existing account and opened a study | |
| Exported that study: rows, and SHA-256 of the file | |
| Production audit result | |
| Where this runbook was wrong or unclear | |
| Test server and its disks destroyed on | |
| **Result:** pass or fail | |
