# Recover from a lost host

Use this when the server that ran the application is gone, or to prove that you
could do without it. It rebuilds the application on an empty server from the
newest backup and what you keep in custody; nothing comes from the old server.
What happened after that backup is lost: with the daily timer, up to a day.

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
| Backup storage: endpoint, bucket, and an access key that can only **read** that bucket | Create another key in the storage account |
| This instance's settings: `.env` without its secrets | Retype them from memory |
| Two people's sign-in, with second-factor recovery, to the storage, domain and email accounts | Wait for each provider's support |

On Cloudflare R2, make the access key an *account* token with *Object Read only*
on that bucket. A *user* token stops working when its owner leaves the account.
This prints the settings:

```bash
grep -vE '^[[:space:]]*(#|$)|(_SECRET|_PASSWORD|_KEY|_KEY_ID|_DSN|DATABASE_URL|_VOLUME)=|^KB_BUNDLE' .env
```

Don't store the other secrets. The new server gets new ones, which also shuts out
anyone who has the old server's disk:

| Secret | How to replace it | What people notice |
|---|---|---|
| `JWT_SECRET` | Random | Everyone signs in again and guests start over; unused verification and password-reset links stop working. API tokens keep working |
| `POSTGRES_PASSWORD` | Random | Nothing |
| `EXTERNAL_DATABASE_URL`, with a managed database | Set a new password at the provider | Nothing |
| `BACKUP_R2_*` for the new server's own backups | New read-and-write key in the storage account | Nothing |
| `R2_KEY`, `R2_SECRET`, if uploads are in a bucket | New key in the storage account | No uploads or exports until it is set |
| `RESEND_API_KEY` | New key in the email account | No verification or reset emails until it is set |
| `FEDERATION_PRIVATE_KEY`, if you exchange mappings | Random; send your peers the new public key | Peers refuse your exports until they add it |
| `GEMINI_API_KEY` | New key in the provider account | No LLM re-match until it is set |
| `UMLS_API_KEY` | New key in the provider account | Nothing: only building a knowledge base uses it |
| `SENTRY_DSN`, alert webhook, metrics token | Copy or create again | Nothing, but operators get no alerts until they are set |
| TLS certificate | Caddy requests one | Nothing |

## Recover

> **For a test,** use a new server with a host name of its own in `DOMAIN`,
> `APP_BASE_URL` and `CORS_ORIGINS`. Leave `RESEND_API_KEY` empty so that nobody
> gets mail from it. Keep the read-only storage key and don't install the backup
> timer: a test's backups must not land among the real ones. With
> `OBJECT_STORE_URL=s3://…`, use a copy of the bucket, because deleting a study
> deletes its file there. Afterwards destroy the server and its disks, which hold
> everyone's data and the key.

**1. Open custody.** Have the key, the storage values and the settings at hand.

**2. Install Docker** with Compose on a server that meets
[DEPLOY.md](../DEPLOY.md) section 1.\
*Check:* `docker run --rm hello-world` works without `sudo`.

**3. Check out the release** that was on `main` when the server was lost; put
that time in the command. If you know the exact commit that was deployed, use
that. A release can restore any backup older than itself, because it upgrades the
database when it starts. It cannot run on a newer database.

```bash
git clone https://github.com/sehyunohlab/MetaHarmonizerApp.git
cd MetaHarmonizerApp
git switch --detach "$(git rev-list -1 --first-parent --before='2026-12-31 02:00 UTC' origin/main)"
```

*Check:* `git log -1` shows a commit from before that time.

**4. Configure and build.** Paste the key at the prompt, which doesn't show it.

```bash
mkdir -p ~/.config/metaharmonizer
(umask 077; read -rsp 'Backup key: ' key; printf '%s\n' "$key" > ~/.config/metaharmonizer/backup.key)
sudo chown 1000:1000 ~/.config/metaharmonizer/backup.key
install -m 600 .env.example .env
```

Add to the end of `.env`, where the last value of a name counts: the settings and
storage values from custody, and a new `JWT_SECRET` and `POSTGRES_PASSWORD`, each
from `openssl rand -hex 32`. `COMPOSE_FILE` must be among them, or Compose loads
the development override. Keep `POSTGRES_DB` and `BACKUP_PREFIX` as they were,
because the backups are stored under those names. [DEPLOY.md](../DEPLOY.md)
section 2 explains the values.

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
permanent release. Don't use `kb-latest`: it may hold another bundle.

```bash
sha=$(sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-f]{64}).*/\1/p' .env.example)
url=https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-${sha:0:12}/kb_offline_bundle.tar.gz
sed -i "s|^KB_BUNDLE_URL=.*|KB_BUNDLE_URL=$url|" .env
docker compose --profile kb run --rm kb-import
```

*Check:* the last line is `[kb-probe] complete offline KB verified`. If the
download isn't found, this release is older than the permanent bundles: start
again from step 3 with the current `main`.

**6. Restore the database.** The list shows the newest backup first. Its line must
say `files=yes` and the fingerprint from step 4. To go further back, set `backup`
to the first word of another line.

```bash
backup_tool list | head -5
backup=$(backup_tool list | awk 'NR == 1 {print $1}')
backup_tool restore --target-database-name metaharmonizer --allow-production --object-key "$backup"
```

`metaharmonizer` is the database's name in `.env`, and `--allow-production` lets
the restore write to it. On a new server it is empty; on a server in use, every
table would be replaced. Skip this step if a managed database survived the server.\
*Check:* the last line starts with `restored s3://`.

**7. Restore the files** of the same backup. This never replaces a file that is
already there, so you can run it again.

```bash
backup_tool restore-files --object-key "$backup"
backup_tool verify
```

*Check:* `verify` counts the users, studies and mappings, shows the time of the
newest event, and ends with `missing files: 0`. A study whose file it lists as
missing can be opened but not exported.

**8. Start.** Point the domain at this server and open ports 80 and 443
([DEPLOY.md](../DEPLOY.md) section 7), then:

```bash
docker compose up -d
curl -fsS --retry 60 --retry-delay 5 --retry-all-errors https://harmonize.example.org/readyz
```

*Check:* the answer contains `"ready":true`.

**9. Verify** the restored data in a browser: sign in to an existing account with
its usual password, open a study and download its harmonized CSV. Then let the
production audit try everything else:

```bash
docker compose exec -T api python -m scripts.production_audit --origin https://harmonize.example.org
```

*Check:* it ends with `AUDIT_OK`.

**10. Protect the new server.** Put a storage key that can also write in `.env`,
take a backup, install the timers and record the deployed commit
([DEPLOY.md](../DEPLOY.md) sections 8 and 9). Revoke the lost server's storage and
API keys. If anyone else may have its disk, [rotate the backup key](#rotate-the-key).\
*Check:* `backup_tool list` shows the new backup first.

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
3. Each of the two people opens the entry on their own computer, runs this and
   pastes the stored key. It must print the fingerprint from step 1, which
   `backup_tool list` also shows for every backup made with this key.

   ```bash
   python3 -c 'import base64, getpass, hashlib; print(hashlib.sha256(base64.urlsafe_b64decode(getpass.getpass("Key: "))).hexdigest()[:16])'
   ```

4. Record the date, the fingerprint and both names.

Repeat step 3 every three months and after each rotation. When someone loses
access to custody, rotate the key, because they could have copied it.

## Rotate the key

A backup can be read only with the key that made it, so the old key stays in
custody until its last backup is gone.

1. Create the next key beside the current one. This prints its fingerprint:

   ```bash
   docker compose run --rm --user "$(id -u):$(id -g)" -v "$HOME/.config/metaharmonizer:/keys" \
     api python -m scripts.backup_postgres keygen --key-file /keys/backup-next.key
   ```

2. Put it in custody and check the stored copy as above, **before** it encrypts
   anything. Check that custody still holds the current key too.
3. Replace the key and take a backup:

   ```bash
   sudo chown 1000:1000 ~/.config/metaharmonizer/backup-next.key
   sudo mv ~/.config/metaharmonizer/backup-next.key ~/.config/metaharmonizer/backup.key
   backup_tool backup
   ```

   *Check:* `backup_tool list` shows the new fingerprint first. Restore that
   backup into a scratch database ([DEPLOY.md](../DEPLOY.md) section 9).
4. Delete the old key from custody once the list no longer shows its fingerprint.
   Monthly backups are kept for a year. `key=not-recorded` marks a backup from
   before fingerprints were recorded, made with the key in use at that time.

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
| **Backup used:** object key and key fingerprint | |
| Custody entry the key came from | |
| **Target environment:** provider, system, CPU, memory, disk | |
| How we know that it never held the key | |
| Release commit, and SHA-256 of its knowledge base | |
| **Restored data,** from `verify`: users, studies, mappings, newest event, missing files | |
| Files restored | |
| Signed in to an existing account and opened a study | |
| Exported that study: rows, and SHA-256 of the file | |
| Production audit result | |
| Where this runbook was wrong or unclear | |
| Test server and its disks destroyed on | |
| **Result:** pass or fail | |
