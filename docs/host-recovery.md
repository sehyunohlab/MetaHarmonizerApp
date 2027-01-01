# Recover from a lost host

Use this when the server that ran the application is gone, or to prove that you
could do without it. It rebuilds the application on an empty server from the
newest backup and what you keep in custody; nothing comes from the old server.
You get back everything up to that backup, at most a day with the daily timer.

CI rehearses steps 4 to 9 on every pull request (*Recover a lost host from its
encrypted backup* in `deploy-smoke.yml`), with a mock engine instead of the
knowledge base.

## Keep in custody

Custody is a place that survives the loss of every application host and that two
named people can open: a shared password-manager vault or a secrets manager,
with multi-factor sign-in. Whoever can open it can read every backup.

| Keep | If it is missing |
|---|---|
| The **backup encryption key**, labelled with its fingerprint | **No backup can be read, ever.** Nobody can make this key again |
| Backup storage: endpoint, bucket, and an access key that can only **read** that bucket | Create another in the storage account |
| This instance's settings: `.env` without its secrets | Retype them from memory |
| Two people's sign-in, with second-factor recovery, to the storage, domain and email accounts | Recovery waits for the provider's support |

For Cloudflare R2, create the access key as an *account* token with *Object Read
only* on that bucket; a *user* token stops working when its owner leaves the
account. This prints the settings:

```bash
grep -vE '^[[:space:]]*(#|$)|SECRET|PASSWORD|KEY|DSN|DATABASE_URL' .env
```

Don't store the other secrets. The new server gets new ones, which also shuts
out whoever may have the old server's disk:

| Secret | How to replace it | What people notice |
|---|---|---|
| `JWT_SECRET` | Random | Everyone signs in again; unused verification and password-reset links stop working. API tokens keep working |
| `POSTGRES_PASSWORD` | Random | Nothing |
| `BACKUP_R2_*` for the new server's own backups | New read-and-write key in the storage account | Nothing |
| `RESEND_API_KEY` | New key in the email account | No verification or reset emails until it is set |
| `R2_KEY`, `R2_SECRET`, if uploads are in a bucket | New key in the storage account | No uploads or exports until it is set |
| `FEDERATION_PRIVATE_KEY`, if you exchange mappings | Random; send peers the new public key | Peers refuse your exports until they add it |
| `GEMINI_API_KEY` | New key in the provider account | No LLM re-match until it is set |
| `SENTRY_DSN`, alert webhook, metrics token | Copy or create again | Nothing; operators get no alerts until they are set |
| TLS certificate | Caddy requests one | Nothing |

## Recover

> **For a test,** use a new server and a hostname of its own, and leave
> `RESEND_API_KEY` empty so that nobody gets mail from it. Don't install its
> backup timer: its backups would land among the real ones. With
> `OBJECT_STORE_URL=s3://…`, use a copy of the bucket, because deleting a study
> deletes its file there. Afterwards destroy the server and its disks, which
> hold everyone's data and the key.

**1. Open custody** and have the key, the storage values and the settings at
hand.

**2. Install** Docker with Compose on a server that meets
[DEPLOY.md](../DEPLOY.md) section 1.
*Check:* `docker run --rm hello-world` works without `sudo`.

**3. Check out the release** that was on `main` when the server was lost; put
that time in the command. If you know the exact commit that was deployed, use
it. The release must not be older than the backup: it upgrades an older database
when it starts, but cannot run on a newer one.

```bash
git clone https://github.com/sehyunohlab/MetaHarmonizerApp.git ~/metaHarmonizer
cd ~/metaHarmonizer
git switch --detach "$(git rev-list -1 --first-parent --before='2026-12-31 02:00 UTC' origin/main)"
```

*Check:* `git log -1` shows a commit from just before that time.

**4. Configure and build.** Paste the key at the prompt; it isn't shown.

```bash
mkdir -p ~/.config/metaharmonizer
(umask 077; read -rsp 'Backup key: ' key; echo "$key" > ~/.config/metaharmonizer/backup.key)
sudo chown 1000:1000 ~/.config/metaharmonizer/backup.key
install -m 600 .env.example .env
```

Edit `.env`: the settings and storage values from custody, then a new
`JWT_SECRET` and `POSTGRES_PASSWORD`, each from `openssl rand -hex 32`. Keep
`POSTGRES_DB` and `BACKUP_PREFIX` as they were: the backups are stored under
those names. [DEPLOY.md](../DEPLOY.md) section 2 explains the values.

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

**5. Import the knowledge base** this release pins, from its permanent release.
Don't use `kb-latest`, which may hold a newer one.

```bash
sha=$(sed -nE 's/^KB_BUNDLE_SHA256=([0-9a-f]{64}).*/\1/p' .env.example)
sed -i "s|^KB_BUNDLE_URL=.*|KB_BUNDLE_URL=https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download/kb-${sha:0:12}/kb_offline_bundle.tar.gz|" .env
docker compose --profile kb run --rm kb-import
```

*Check:* the last line is `[kb-probe] complete offline KB verified`.

**6. Restore the database.** The first line of the list is the newest backup; to
go further back, set `backup` to the start of another line.

```bash
backup_tool list | head -5
backup=$(backup_tool list | awk 'NR == 1 {print $1}')
backup_tool restore --target-database-name metaharmonizer --allow-production --object-key "$backup"
```

`--allow-production` lets it fill the database named in `.env`, which is empty on
a new server. On a server in use it would replace every table. If a managed
database survived the server, skip the restore.

*Check:* the line said `files=yes` and the fingerprint from step 4, and the
counts are what you expect:

```bash
docker compose exec -T postgres psql -U mh -d metaharmonizer -c 'SELECT
  (SELECT count(*) FROM users) users, (SELECT count(*) FROM studies) studies,
  (SELECT count(*) FROM mappings) mappings, (SELECT max(created_at) FROM audit_events) newest_event'
```

**7. Restore the files** of the same backup. It never replaces a file that is
already there, so you can run it again.

```bash
backup_tool restore-files --object-key "$backup"
```

*Check:* this names every file the database refers to that is missing, so it
should print nothing. A study it names cannot be exported.

```bash
docker compose exec -T postgres psql -U mh -d metaharmonizer -Atc "SELECT file_path FROM studies
  WHERE file_path IS NOT NULL UNION SELECT source_path FROM schema_versions WHERE source_path IS NOT NULL" |
  docker compose run --rm -T --no-deps api sh -c \
    'cd data/uploads && while read -r file; do [ -f "$file" ] || echo "missing: $file"; done'
```

**8. Start.** Point the domain's DNS records at this server and open ports 80
and 443, then:

```bash
docker compose up -d
curl -fsS --retry 60 --retry-delay 5 --retry-all-errors https://harmonize.example.org/readyz
```

*Check:* the answer contains `"ready":true`.

**9. Verify** with the restored data: sign in to an existing account with its
usual password, open a study and download its harmonized CSV. Then let the
production audit exercise everything else:

```bash
docker compose exec -T api python -m scripts.production_audit --origin https://harmonize.example.org
```

*Check:* it ends with `AUDIT_OK`.

**10. Protect the new server.** Replace the read-only storage key in `.env` with
one that can also write, take a backup and install its timer
([DEPLOY.md](../DEPLOY.md) section 9); install the other timers and record the
deployed commit (section 8). Revoke the lost server's storage and API keys, and
if someone else may have its disk, [rotate the backup key](#rotate-the-key).
*Check:* `backup_tool list` shows the new backup first.

Jobs that were waiting or running are not in any backup. Their studies turn to
failed on their own, a waiting one after a day; their owners upload them again.

## Put the key in custody

Do this before the first backup counts as one. Define `backup_tool` from step 4
in the checkout on the server.

1. Print the fingerprint with `backup_tool fingerprint`. It identifies the key
   without revealing it.
2. Show the key with `sudo cat ~/.config/metaharmonizer/backup.key` and copy it
   from the terminal straight into a new custody entry named
   `MetaHarmonizer backup key <fingerprint>`. Never send it by chat, email or
   ticket.
3. Each of the two people opens the entry on their own computer, runs this, and
   pastes the stored key. It must print the fingerprint from step 1, which
   `backup_tool list` also shows for the newest backup.

   ```bash
   python3 -c 'import base64, getpass, hashlib; print(hashlib.sha256(base64.urlsafe_b64decode(getpass.getpass("Key: "))).hexdigest()[:16])'
   ```

4. Record the date, the fingerprint and both names with your access reviews.

Repeat step 3 every three months and after each rotation. When someone loses
access to custody, rotate the key: they could have copied it.

## Rotate the key

Backups stay readable only with the key that made them, so the old key stays in
custody until its last backup is gone.

1. Create the next key beside the current one; this prints its fingerprint:

   ```bash
   docker compose run --rm --user "$(id -u):$(id -g)" -v "$HOME/.config/metaharmonizer:/keys" \
     api python -m scripts.backup_postgres keygen --key-file /keys/backup-next.key
   ```

2. Put it in custody and check the stored copy, as above, **before** it encrypts
   anything. Check that custody still holds the current key too.
3. Switch, then back up:

   ```bash
   sudo chown 1000:1000 ~/.config/metaharmonizer/backup-next.key
   sudo mv ~/.config/metaharmonizer/backup-next.key ~/.config/metaharmonizer/backup.key
   sudo systemctl start metaharmonizer-backup.service
   ```

   *Check:* `backup_tool list` shows the new fingerprint first. Restore that
   backup into a scratch database ([DEPLOY.md](../DEPLOY.md) section 9).
4. Delete the old key from custody once the list no longer shows its
   fingerprint. Monthly backups are kept for a year. `key=not-recorded` marks a
   backup from before fingerprints were recorded, made with the key in use then.

To restore a backup made with an older key, mount that key instead; the error
for a wrong key names the fingerprint it needs. If a key may have leaked, also
replace the storage access key, and delete the backups it made as soon as newer
ones cover them.

## Recovery test record

Copy this table to `docs/host-recovery-test-YYYY-MM-DD.md` and fill it in. This
repository is public: leave out names of studies and users.

| | |
|---|---|
| Date, start and end (UTC) | |
| Carried out by, witnessed by | |
| **Backup used:** object key, and fingerprint of its key | |
| Custody entry the key came from | |
| **Target environment:** provider, system, CPU, memory, disk | |
| How we know it never held the key | |
| Release commit, and SHA-256 of its knowledge base | |
| **Restored data:** users, studies, mappings, newest event | |
| Files restored, and files missing (step 7) | |
| Signed in to an existing account and opened a study | |
| Exported that study: rows, SHA-256 of the file | |
| Production audit result | |
| Where this runbook was wrong or unclear | |
| Test server and its disks destroyed on | |
| **Result:** pass or fail | |
