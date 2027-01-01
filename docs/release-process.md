# From a code change to production

This is the complete release path for another developer or operator. Merging a
pull request does **not** automatically change production. Application releases
are deliberately operator-triggered after protected checks pass.

It describes a deployment that follows `main`, such as the public demonstrator.
An institution that runs tagged releases upgrades with
[upgrading.md](upgrading.md).

## Roles

| Role | Responsibility | Access required |
|---|---|---|
| Developer | Implement a focused change, add tests, open a pull request | Repository write access |
| Maintainer/reviewer | Review behavior, migrations, security, and evidence; merge only green work | Repository maintain/write access |
| Production operator | Back up, deploy an exact merged commit, verify, and roll back if needed | Individual SSH key plus approved backup/systemd access |
| Organization owner | Manage branch protection, Actions secrets, deploy keys, and repository roles | Repository admin/organization owner |

A developer does not need production SSH access. A production operator should
not deploy an unmerged branch.

## 1. Make and validate a change

Start from current `main`:

```bash
git switch main
git pull --ff-only origin main
git switch -c feature/short-description
```

Run the smallest relevant checks while developing, then the owning suite before
opening a pull request:

```bash
# Python
ruff check backend scripts mcp
cd backend && pip install -r requirements-dev.txt && pytest -q

# Frontend
cd frontend && npm ci && npm run build && npm test -- --coverage

# MCP
cd mcp && pytest tests -q

# Browser tests require a running stack
cd e2e && npm ci && npx playwright test
```

Never commit `.env`, credentials, production data, uploaded studies, backup
keys, or provider recovery information.

## 2. Open and review a pull request

The pull request must state:

- user-visible behavior;
- tests run;
- whether configuration changes;
- whether database migrations are added;
- whether the KB, object storage, or deployment shape changes;
- rollout and rollback risk.

Protected CI repeats:

- backend tests and coverage;
- frontend typecheck, build, tests, and coverage;
- MCP tests;
- Python and npm dependency audits;
- secret scanning and CodeQL;
- deployment configuration and image scanning;
- external PostgreSQL deployment;
- encrypted dump/encrypt/decrypt/scratch-restore;
- authenticated browser journey and downloads;
- the production audit that every deploy runs, against the same stack with the
  mock engine (the live audit after a deploy also covers the real engine and KB).

Merge only when every required check passes and review conversations are
resolved.

Branch protection doesn't require a pull request to be up to date with
`main`, so nobody has to click **Update branch**. Two PRs that pass on their
own can still break `main` together, so Application CI, Container Deployment
Smoke and Security Gates, the workflows behind the required checks, also run
on `main` every night. When a scheduled run fails or is cancelled (a job that
reaches its time limit ends cancelled), **Automatic Run Alert** opens an issue
titled `Automatic run failed: <workflow>` that assigns and @mentions the
maintainers (see
[Confirming an automation pull request](#confirming-an-automation-pull-request)),
or comments on the one already open, so GitHub emails them. Besides the
nightly runs, that covers Real Engine Regression, Schema Registry Sync,
Knowledge Base Refresh, Engine Watch and Dependency Auto-Merge. GitHub tells
no workflow when a run the automation started ends, so such a workflow
reports its own failure: the Knowledge Base Refresh started after a schema or
engine merge files the same issue, and Engine Upgrade opens its own. Fix the
cause, then close the issue. A new workflow with a schedule goes on the
alert's list, and one the automation starts reports its own failure: the
script tests fail otherwise.

## 3. What happens after merge?

### Application code

Nothing changes in production automatically. The operator selects the exact
merged commit and runs the application deployment command.

### Engine upgrades

The engine is a wheel built from an exact upstream `shbrief/MetaHarmonizer`
commit, recorded in `backend/vendor/ENGINE_REF`. **Engine Watch** checks
upstream `main` daily. When it has moved, **Engine Upgrade** builds the new
wheel, runs the engine boundary check, the mock contract suite and the
real-engine smoke, and opens a PR that lists upstream's changes. Each upstream
commit gets one automatic attempt; a failed attempt opens an issue. A
maintainer opening the PR confirms it: it merges itself once the real-engine
regression and the required checks pass on it (see
[Automation pull requests](#automation-pull-requests)). Production runs the new
engine only after the merged commit is deployed as application code.

### Knowledge-base releases

The KB has a separate automated lifecycle. A scheduled or manually triggered
workflow builds and benchmarks a candidate bundle, publishes it in a release of
its own and in `kb-latest`, and
opens its checksum update. It also runs after an engine upgrade or a
target-schema dictionary change merges, if that changed what the KB is built
from. Production installs a refreshed bundle only after its checksum update is
merged: it checks hourly, stages the bundle pinned on `main` in new volumes,
probes all indexes, switches API/worker, and restores the previous volumes if
validation fails.

### Automation pull requests

Engine Upgrade and Knowledge Base Refresh open their PRs with the automation
GitHub App when the `AUTOMATION_APP_ID` and `AUTOMATION_APP_PRIVATE_KEY`
secrets exist, so the required checks run on them. An organization owner
creates the App with **Contents** and **Pull requests** read/write access and
installs it on this repository. Without it, the workflow token opens the PR;
GitHub doesn't start other workflows for such PRs, so a maintainer closes and
reopens the PR.

If GitHub refuses, for example because the organization doesn't let Actions
create pull requests, the run still succeeds with a warning. It opens an issue
titled like `Confirm the new knowledge base: open its pull request (<branch>)`
whose link opens the PR with its title and description filled in. The issue is
assigned to the maintainers and @mentions them, so GitHub emails them, and it
says what is waiting and what opening the PR does. A rerun comments on the same
issue and mentions them again. The checks run because a person opens the PR,
and merging it closes the issue. A newer KB checksum or engine bump closes the
PRs and issues it supersedes. Schema Registry Sync opens its PR the same way,
and the issue for a failed engine upgrade also assigns and @mentions them.

#### Confirming an automation pull request

A maintainer opening an automation PR, from the issue link or by closing and
reopening it, confirms it. The maintainers are the GitHub logins in the
repository variable `AUTOMATION_MAINTAINERS` (**Settings → Secrets and
variables → Actions → Variables**), separated by spaces or commas; without the
variable, `AhmedOsamaAli`. The automation notifies only them, and only they can
confirm. List organization members with write access: in an organization's
repository GitHub sends @mention notifications only to its members, and only
people with write access or organization members can be assigned. If an
assignment fails, the issue still @mentions them.

**Confirm Automation PR** then checks that the PR comes from this repository's
automation branch and changes nothing but what that automation writes, and
turns on squash auto-merge. Nothing else needs a click:

| PR | Merges itself when | After the merge | Production |
|---|---|---|---|
| KB checksum: `kb-refresh/sha-<hex>`, only the `KB_BUNDLE_SHA256=` line | the required checks pass | nothing more | switches to the new KB within about an hour, with no deploy; if the bundle fails its checks on the server, it keeps the current KB |
| Schema sync: `chore/schema-registry-sync`, only `backend/data/schema/registry/` | the required checks pass | Knowledge Base Refresh rebuilds the corpora of changed dictionaries and opens its own checksum PR to confirm | gets the new schemas at the next app deploy |
| Engine bump: `engine-bump/<hex>`, only `backend/vendor/` and `backend/requirements.txt` | the real-engine regression and the required checks pass | Knowledge Base Refresh rebuilds the KB only if upstream changed code it depends on | runs the new engine after the next app deploy |

GitHub starts no workflows for the workflow token's pushes, so an auto-merge
starts no push workflows: the workflow starts Knowledge Base Refresh itself,
with `compare_to` set to the commit before the merge; a merge by a person
starts it through its push trigger. Nor does GitHub close the confirm issue or
delete the branch after such a merge, so the workflow does both; if either
fails, its run fails after Knowledge Base Refresh has started.

If the regression or a required check fails, the PR conflicts with `main`,
auto-merge is turned off, the PR is closed, or it hasn't merged after three
hours, the workflow stops: it turns auto-merge off if it is on, comments with
what to do, @mentioning the maintainers, and fails. Closing and reopening the
PR confirms it again.

#### Dependency updates and leftover branches

Dependency Auto-Merge turns on squash auto-merge for Dependabot's labeled minor
and patch updates, so each merges itself when its required checks pass.

A merge that auto-merge makes for the workflow token doesn't delete the head
branch, unlike a merge by a person. Its daily sweep (06:17 UTC) deletes the
branches whose PRs are all merged or closed and that still point at one of
those PRs' heads.
It keeps `main`, protected branches, branches an open PR uses, and branches
without a PR, such as an automation branch waiting for its PR to be opened.
**Restore branch** on a closed PR's page brings its deleted branch back.

#### Making sure the email arrives

Each maintainer checks once, in their own GitHub settings:

- In [notification settings](https://github.com/settings/notifications), the
  setting for conversations you participate in, which covers @mentions and
  assignments, has **Email** selected.
- The default notifications email is a verified address. If **Custom routing**
  sends the `sehyunohlab` organization's notifications elsewhere, they arrive at
  that verified address instead. If the organization restricts notification
  email to a domain, verify an address in it.
- The repository's **Watch** menu isn't set to **Ignore**, which turns off all
  of its notifications.

### Admin changes

User roles, learned decisions, schema versions, and aliases made through the
admin interface take effect through their own persistence path; they do not
require an application image deployment.

## 4. Routine application deployment

The production command treats running image identity, the served SPA revision,
the live Alembic revision, and a durable state record as the deployed state.
Git checkout `HEAD` and a mutable `latest` tag are not accepted as proof.

### One-time state bootstrap

Before the first release with this process, record the last independently
verified live commit. The checkout must still be at that live commit because
tracked Caddy configuration and metadata samples are runtime inputs. Fetch the
new deployment tool without changing the checkout:

```bash
git fetch --all --tags --prune
LIVE=<known-currently-deployed-40-character-commit>
test "$(git rev-parse HEAD)" = "$LIVE"
git show origin/main:scripts/deploy_revision.sh > /tmp/deploy_revision.sh
chmod 700 /tmp/deploy_revision.sh
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
  /tmp/deploy_revision.sh --record-current "$LIVE"
rm /tmp/deploy_revision.sh
git show origin/main:deploy/systemd/metaharmonizer-kb-update.service \
  > /tmp/metaharmonizer-kb-update.service
sudo install -m 0644 /tmp/metaharmonizer-kb-update.service /etc/systemd/system/
rm /tmp/metaharmonizer-kb-update.service
sudo systemctl daemon-reload
```

This verifies public readiness and records the running API image, current web
image, and database revision under
`~/.local/state/metaharmonizer/deploy/current.env`. It also installs the
hardened operator command at
`~/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh`, independent of
later checkout changes. Run bootstrap only once. Do not delete or recreate that
record to bypass a later mismatch; investigate the drift first.

### Normal release

Deploy the commit of `main`, not a release tag, even where both are the same
commit: after a deployment by tag, the knowledge-base updater stays with that
release instead of following `main`.

The routine command accepts the exact `origin/main` commit and refuses:

- a checkout commit different from the recorded live commit;
- tracked changes or untracked/ignored files in release build inputs;
- a target other than the current `origin/main` (or a release, as described in
  [upgrading.md](upgrading.md));
- an `.env` without `COMPOSE_FILE`, which names the Compose files of this host;
- a mismatch between the state record and the running API, SPA, or database;
- a ref that does not know the live Alembic revision;
- any release that changes migration-related files;
- a concurrent application or KB rollout;
- a failed backup, preflight, readiness check, or production audit.

First run the dry check:

```bash
git fetch --all --tags --prune
TARGET=$(git rev-parse origin/main)
DEPLOY_TOOL="$HOME/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh"
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
DEPLOY_DRY_RUN=1 \
  "$DEPLOY_TOOL" "$TARGET"
```

Then deploy:

```bash
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
  "$DEPLOY_TOOL" "$TARGET"
```

The command:

1. acquires the lock shared with the KB updater, which also pauses the 5-minute
   health checks until it is released;
2. verifies recorded commit, image, SPA, and database identity;
3. pauses the KB timer and waits for any old updater process to finish;
4. runs and verifies the encrypted backup service;
5. tags the recorded API and web images for recovery;
6. stops API, worker, and Caddy before changing any tracked bind-mounted input;
7. checks out and builds the exact target with immutable revision labels;
8. preflights dependencies, KB assets, and Alembic head;
9. runs the idempotent Alembic command, publishes the SPA, and recreates
   services;
10. checks API/worker health, public readiness, the running API image, and the
    served SPA revision;
11. runs the self-cleaning authenticated production audit;
12. pins the checkout to the deployed revision, restarts the KB timer, and
    atomically records the current and immediately previous image IDs.

Any command error or `INT`, `TERM`, or `HUP` before success triggers idempotent
recovery of the old image tags, SPA, services, checkout, and KB timer. There is
no routine flag to skip the backup, deploy an unmerged branch, or skip the
audit. Builds occur inside the maintenance window because changing the checkout
while the previous services run would mix revisions through tracked bind
mounts.

## 5. Database-schema changes

The routine deployment command intentionally refuses migration-file changes.
A schema release therefore uses an announced maintenance window and a reviewed
operator plan rather than a bypass flag.

Before maintenance:

1. Add an Alembic migration with explicit upgrade and downgrade behavior.
2. Run migration contract tests and the encrypted backup/scratch-restore check
   in protected CI.
3. Record the expected current and target Alembic revisions in the pull request.
4. State whether the old application is compatible with the new schema and
   whether downgrade loses or transforms data.
5. Merge only after the migration and rollback plan are approved.

Run a dry check from the still-deployed checkout:

```bash
git fetch --all --tags --prune
TARGET=$(git rev-parse origin/main)
EXPECTED_FROM=<reviewed-current-alembic-revision>
EXPECTED_TO=<reviewed-target-alembic-revision>
DEPLOY_TOOL="$HOME/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh"
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
DEPLOY_DRY_RUN=1 \
  "$DEPLOY_TOOL" --schema "$TARGET" "$EXPECTED_FROM" "$EXPECTED_TO"
```

After approval of the maintenance window, remove `DEPLOY_DRY_RUN=1`. Schema mode
uses the same exact-state checks, shared lock, backup, image retention, build,
preflight, readiness, audit, and atomic record as a routine release. It also
requires the live revision to equal `EXPECTED_FROM` and the target image head
to equal `EXPECTED_TO`.

```bash
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
  "$DEPLOY_TOOL" --schema "$TARGET" "$EXPECTED_FROM" "$EXPECTED_TO"
```

Before Alembic starts, any failure restores the recorded release. From the
instant Alembic starts, failure or termination is fail-closed: API, worker,
Caddy, and the KB timer remain stopped; the old state record and both image sets
remain available. The operator must then choose the reviewed path:

- bring the recorded release back with `--recover`, as shown below; or
- when undoing the migration is unsafe, repair or roll forward with writes
  stopped, check image/SPA/database identity and health, then run
  `--finalize-schema` for the target and expected Alembic revision.

```bash
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
  "$DEPLOY_TOOL" --recover
```

It reads the live revision from the database, runs `alembic downgrade` in the
image that migrated it, starts the retained images of the recorded release, waits
until the site is ready, and restarts the KB timer. Undoing a migration removes
what was stored in the columns and tables it added.
For a repaired roll-forward, keep the services stopped until the target image,
SPA, and database revision are mutually compatible. Then recreate the services,
verify readiness, and finalize the durable state before restarting KB updates:

```bash
git switch --detach "$TARGET"
docker compose run --rm web
docker compose up -d --no-deps --force-recreate api worker caddy
curl --retry 30 --retry-all-errors --retry-delay 2 \
  --fail --silent --show-error https://metaharmonizer.online/readyz
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
  "$DEPLOY_TOOL" --finalize-schema "$TARGET" "$EXPECTED_TO"
sudo systemctl start metaharmonizer-kb-update.timer
```

Restoring the pre-release database backup is a separate destructive recovery
decision because it discards writes made after that backup. The
`--finalize-schema` command verifies the new image labels, served SPA revision,
expected Alembic revision, readiness, and production audit before replacing the
durable deployment record.

Never infer backward compatibility merely because a migration appears additive.

## 6. Configuration-only changes

`.env.example` documents available variables; production `.env` is host-only
and must never enter Git.

For a reviewed configuration change:

1. Record the old non-secret value privately.
2. Edit production `.env` with mode `0600`.
3. Render and validate the production Compose configuration.
4. Recreate only affected services.
5. Verify `/readyz`, the running environment value, and the relevant workflow.
6. Restore the previous value if validation fails.

Changes to secrets additionally require provider-side rotation and recovery
verification.

## 7. Rollback

The deployment command retains the immediately previous API and web images.
For an explicit revision rollback, first run:

```bash
DEPLOY_TOOL="$HOME/.local/state/metaharmonizer/deploy/bin/deploy_revision.sh"
DEPLOY_DRY_RUN=1 \
DEPLOY_BASE_URL=https://metaharmonizer.online \
DEPLOY_REPO_ROOT="$PWD" \
  "$DEPLOY_TOOL" --rollback <previous-commit>
```

Remove `DEPLOY_DRY_RUN=1` only after the compatibility check passes.
Rollback uses the same shared lock, backup, image identity, health, production
audit, signal recovery, and durable state update as a forward release.
A target that does not know the live Alembic revision could not start, so the
rollback is refused unless you also name both revisions, the live one and the
target's. The refusal prints that command, and what undoing each migration
removes:

```bash
  "$DEPLOY_TOOL" --rollback <previous-commit> <live-revision> <target-revision>
```

It is refused entirely when one of the migrations cannot be undone. The immediately
previous release uses its exact retained image IDs, including the first
rollback to a pre-label release. A successful rollback leaves the checkout
detached at that revision so tracked runtime inputs remain consistent; the
stable deployment tool remains available for the next forward release.

## 8. Required release record

For every production deployment, retain:

- merged pull request;
- deployed commit SHA;
- required-check result;
- backup success/object timestamp;
- Alembic revision before and after;
- cutover duration;
- readiness and production-audit result;
- rollback image/ref;
- any configuration or KB version change.

## Current demonstrator behavior

The public demonstrator follows this manual application-release process. KB
updates are automated separately. Another developer can contribute through a
normal protected pull request; only an authorized operator performs the final
production command.
