# Upgrading a running deployment

For an institution that runs a release of MetaHarmonizerApp and wants the next
one, without losing data and with a way back. The public demonstrator follows
`main` instead and is deployed as [release-process.md](release-process.md)
describes.

Everything below runs on the host, in the folder of the installation, as the user
who installed it.

## Supported upgrades

| From | To | Database | Way back |
|---|---|---|---|
| v0.2.0 | v0.3.0 | one migration: adds the empty column `job_runs.owner_id` | yes; drops that column and what v0.3.0 stored in it |

Only the upgrades in this table are supported. Each was rehearsed with the
[Upgrade Rehearsal](../.github/workflows/upgrade-rehearsal.yml) workflow: on a
populated installation it compares every database row, stored file and export
before and after the upgrade, and again after the rollback. To skip a release
that is not listed, upgrade one release at a time.

The deploy tool reads the first two columns of this table from `main` and refuses
any other upgrade. So an upgrade that turns out to be faulty can be taken off the
list, and the check below reports it.

## How long it takes

An upgrade takes about MINUTES_UPGRADE minutes, and the site is down for about
MINUTES_DOWN of them, while the images are built. Nothing a curator saved is lost,
but ask them to finish first: a harmonization that is running when the services
stop starts again afterwards.

## Before your first upgrade

1. The services from [DEPLOY.md, section 8](../DEPLOY.md#8-operations) are
   installed, and a backup works ([section 9](../DEPLOY.md#9-encrypted-postgresql-backups-to-s3-compatible-storage)).
2. `COMPOSE_FILE` is set in `.env`. The tool uses exactly the files it lists, so a
   managed database or an overlay of your own stays in use. Keep files of your own
   outside the repository folder: the tool refuses to build while unknown Compose
   files are in it.
3. Take the deploy tool from the release you upgrade *to*, and tell it once what
   is running now:

   ```bash
   git fetch --tags origin
   git show v0.3.0:scripts/deploy_revision.sh > ~/deploy_revision.sh
   chmod 700 ~/deploy_revision.sh
   export DEPLOY_BASE_URL=https://harmonize.example.org DEPLOY_REPO_ROOT="$PWD"
   ~/deploy_revision.sh --record-current v0.2.0
   ```

   The folder must still be at the running release (`git describe --tags` shows
   it). Later upgrades skip `--record-current`.

## 1. Check

```bash
git fetch --tags origin
DEPLOY_DRY_RUN=1 ~/deploy_revision.sh v0.3.0
```

This changes nothing. It reports:

- the running and the new version, and whether the upgrade is supported;
- the migrations that will run, and what undoing each of them would remove;
- whether you can roll back afterwards;
- whether the knowledge base changes, and whether the new one can be downloaded;
- settings that are new, no longer used, or have another default. Your `.env`
  keeps the values it has, so adopt a new default by editing it;
- the age of the last backup, and the free disk space.

It ends with `Dry run passed`, or lists every `PROBLEM` and fails. Solve those
first.

### When there is no way back

The check says so before you start. A rollback is not possible when:

| Condition | What the check says | What is left |
|---|---|---|
| A migration cannot be undone | `PROBLEM: No way back by rollback, because these migrations cannot be undone` with the reason. The upgrade also refuses to start until you set `DEPLOY_ACCEPT_NO_ROLLBACK=1` | Restoring the backup, which loses everything written since |
| Another release was deployed since | The rollback check says `images built again` instead of `exact retained image IDs`. Images built again can contain newer packages than the release was tested with | Roll back before you upgrade again |
| The host was replaced | The same: the retained images were on the old host | Install the old release and restore the backup |

Undoing a migration removes what the new release stored in the columns or tables
it added; the check names them. Everything else stays, including studies created
on the new release.

## 2. Upgrade

```bash
~/deploy_revision.sh v0.3.0
```

The tool makes and verifies a backup, keeps the running images, builds the new
ones, tests them against your knowledge base, runs the migrations, starts the new
version, and runs the production audit against your site. If anything fails before
the migrations start, it puts the old version back by itself. If it fails after
that, it stops the site rather than guess: see [below](#if-the-upgrade-stops-halfway).

## 3. Afterwards

1. Install the services of the new release: repeat the first step of
   [DEPLOY.md, section 8](../DEPLOY.md#8-operations).
2. Install its knowledge base now, or let the hourly timer do it:

   ```bash
   sudo systemctl start metaharmonizer-kb-update.service
   journalctl -u metaharmonizer-kb-update.service -n 20 --no-pager
   ```

   It ends with `KB_DEPLOY_OK` or `KB_ALREADY_CURRENT`. An installation of a
   release keeps that release's knowledge base until the next upgrade.
3. Edit `.env` for the settings the check listed, then run `docker compose up -d`.
4. Sign in, open a study from before the upgrade, and export it.

## Roll back

```bash
DEPLOY_TOOL=~/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh
DEPLOY_DRY_RUN=1 "$DEPLOY_TOOL" --rollback v0.2.0
```

If the new release migrated the database, this refuses and prints the command that
also undoes the migrations, with both database revisions, such as:

```bash
"$DEPLOY_TOOL" --rollback v0.2.0 5b9e51a0afc6 4799218c78c3
```

Run that one with `DEPLOY_DRY_RUN=1` first as well. The older release could not
start otherwise: it stops at a database revision it does not know. The rollback
makes another backup, undoes the migrations with the newer images, and starts the
retained images of the old release. Then start
`metaharmonizer-kb-update.service` to bring that release's knowledge base back.

## If the upgrade stops halfway

The message `Application write services and the KB timer remain stopped` means that
the migrations had started. The data is safe, in the database and in the backup the
upgrade made first. Follow
[release-process.md, section 5](release-process.md#5-database-schema-changes).

## For maintainers: releasing a version others can upgrade to

1. Add the row for the new release to the table above, in the pull request that
   prepares it.
2. Run **Upgrade Rehearsal** from the Actions tab: the previous release, `main`, and
   the name the release will get.
3. Tag the release when the run passed, and add its report to
   [the records](#records).

## Records

None yet.