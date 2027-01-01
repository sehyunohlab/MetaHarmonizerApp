# Deployment review resolution

This is the record of every defect found in deploying MetaHarmonizerApp from its
repository and documentation, and of how each was resolved. It covers:

- the report of an independent tester, who followed the guide from a fresh
  checkout;
- what we found afterwards, by running [DEPLOY.md](../DEPLOY.md) and the
  application on clean hosts and reading the code.

Each entry keeps its number. Its state is one of:

- **Eliminated:** the cause is gone. Someone who follows the guide does not meet
  it.
- **Documented:** the condition still exists. The guide says what to do about it.
- **Tested:** the tester could not run this step. It is now exercised as the entry
  describes.
- **Open:** not fixed on `main` yet.

"This change" is the pull request that added the entry. GitHub keeps the logs of the
linked runs for at most 90 days.

## Summary

| No. | Defect | Found by | State | Resolved by |
|---|---|---|---|---|
| [DEP-01](#dep-01) | The bundle build's prerequisites were not listed | Tester | Eliminated | [#51], this change |
| [DEP-02](#dep-02) | The guide packaged the knowledge base before building it | Tester | Eliminated | [#51] |
| [DEP-03](#dep-03) | Building the knowledge base takes hours | Tester | Eliminated | [#51] |
| [DEP-04](#dep-04) | The first task built a missing knowledge base online | Tester | Eliminated | [#51] |
| [DEP-05](#dep-05) | A job stayed in processing and never ended | Tester | Eliminated | [#147], [#204] |
| [DEP-06](#dep-06) | TLS and the domain were not tested | Tester | Tested | [#51], this change |
| [DEP-07](#dep-07) | The external database was not tested | Tester | Tested | [c4772e2], this change |
| [DEP-08](#dep-08) | Encrypted backups were not tested | Tester | Tested | [#51] |
| [DEP-09](#dep-09) | cBioPortal's validation was skipped | Tester | Tested | [#51], [#190] |
| [DEP-10](#dep-10) | Every command stopped for two settings the guide named later | Us | Eliminated | This change |
| [DEP-11](#dep-11) | The first command needed an image nothing had built | Us | Eliminated | This change |
| [DEP-12](#dep-12) | The site was public before it had an administrator | Us | Eliminated | This change |
| [DEP-13](#dep-13) | DNS and firewall conditions were missing, and a failed certificate had no remedy | Us | Documented | This change |
| [DEP-14](#dep-14) | The bundle build failed on a current Linux and fetched unused GPU packages | Us | Eliminated | This change |
| [DEP-15](#dep-15) | The bundle build failed its own check after hours | Us | Eliminated | This change |
| [DEP-16](#dep-16) | Nobody but the first administrator could sign in | Us | Documented | This change |
| [DEP-17](#dep-17) | The settings file said email links are in the log | Us | Eliminated | This change |
| [DEP-18](#dep-18) | The advice on secrets failed on Ubuntu and allowed unusable passwords | Us | Eliminated | This change |
| [DEP-19](#dep-19) | The health checks misled and hid the reason for a failure | Us | Eliminated | This change |
| [DEP-20](#dep-20) | The managed-database steps started the site too early and rejected common URLs | Us | Documented | This change |
| [DEP-21](#dep-21) | Studies named the published knowledge base even when another was installed | Us | Documented | This change |
| [DEP-22](#dep-22) | The account command kept running old code after an upgrade | Us | Eliminated | This change |
| [DEP-23](#dep-23) | The log held part of each new password's hash | Us | Eliminated | [#207] |
| [DEP-24](#dep-24) | The disk requirement was too low | Us | Open | |
| [DEP-25](#dep-25) | A release cannot be installed once the knowledge base is rebuilt | Us | Open | |
| [DEP-26](#dep-26) | The knowledge-base timer ignores the installed release | Us | Open | |
| [DEP-27](#dep-27) | The upgrade tool refuses tagged releases | Us | Open | |
| [DEP-28](#dep-28) | Backups hold only the database | Us | Open | |
| [DEP-29](#dep-29) | Guest access is on by default | Us | Open | |
| [DEP-30](#dep-30) | Two scripts check the public demonstrator | Us | Open | |
| [DEP-31](#dep-31) | Monitoring fails with a managed database | Us | Open | |
| [DEP-32](#dep-32) | The backup service starts an unused database | Us | Open | |
| [DEP-33](#dep-33) | The shipped services expect another folder | Us | Open | |
| [DEP-34](#dep-34) | The developer setup downloaded no knowledge base | Us | Eliminated | This change |
| [DEP-35](#dep-35) | Every deployment is rolled back without a federation key | Us | Open | |
| [DEP-36](#dep-36) | The log keeps uploaded values | Us | Open | |
| [DEP-37](#dep-37) | Every job leaves a result file behind | Us | Open | |
| [DEP-38](#dep-38) | Error reports contain email addresses and links | Us | Open | |
| [DEP-39](#dep-39) | A Gemini key enables a function that always fails | Us | Open | |
| [DEP-40](#dep-40) | Sessions that expire are never deleted | Us | Open | |
| [DEP-41](#dep-41) | A database newer than PostgreSQL 17 cannot be backed up | Us | Documented | This change |
| [DEP-42](#dep-42) | The log hides why an email was refused | Us | Open | |

## Found by the independent tester

### DEP-01

**The prerequisites of the bundle build were not listed.** `package_kb` failed
because the backend's Python dependencies, including MetaHarmonizer, PyTorch and
FAISS, were not installed.

- **Resolution:** the guide gives the command that installs them ([#51],
  16 September 2026). Section 3 now lists the dependencies, names Linux, Python 3.12
  and its `venv` module, and uses a virtual environment (this change; see
  [DEP-14](#dep-14)).
- **State:** eliminated.
- **Verified:** in an empty Ubuntu 24.04, 1 January 2027: section 3's own commands
  installed the dependencies and ran to the end ([run][w3]; [DEP-15](#dep-15) says
  what that run left out).

### DEP-02

**The guide packaged the knowledge base before building it.** `package_kb` came
first, without the build it depends on, and only warned when parts were missing.

- **Resolution:** the guide builds before it packages, and `package_kb` stops and
  names the missing parts unless the knowledge base is complete ([#51], 16 September
  2026). The step for the per-field corpora came with [#94], 18 October 2026.
- **State:** eliminated.
- **Verified:** the guide's commands ran in its order on 1 January 2027 ([run][w3];
  [DEP-15](#dep-15) says what that run left out).
  `test_package_fails_closed_when_assets_are_incomplete` covers the refusal.

### DEP-03

**Building the knowledge base takes hours.** Disease/NCIt alone took the tester
18 minutes 15 seconds, without the other ontologies, packaging or import. The full
build started on 4 December 2026 took almost seven hours ([run][kb1]).

- **Resolution:** a deployment no longer builds anything. It downloads the published
  bundle, checks its SHA-256 and imports it ([#51], 16 September 2026). Only
  maintainers build a bundle, in a workflow that can resume from a checkpoint.
- **State:** eliminated for deployments. The build itself is still long.
- **Verified:** on a clean host, 1 January 2027, download, import and check
  together took just over three minutes ([run][w1]).

### DEP-04

**The first task built a missing knowledge base online.** The tester's bundle held
only disease/NCIt. Their file had a `body_site` column, so the first job started
to build UBERON.

- **Resolution:** the same completeness check runs in four places ([#51],
  16 September 2026). The import ends with it. `/readyz` reports the API as not ready
  while a part is missing. The API refuses an upload that needs the missing part,
  and the message names the command that installs it. The worker checks once more
  before it starts the engine.
- **State:** eliminated.
- **Verified:** on a clean host, 1 January 2027 ([run][w1]). With the published
  bundle, the first task, a table with a `body_site` column, finished in 18 seconds.
  With the UBERON corpus removed, as in the tester's case, `/readyz` answered 503 and
  so did the upload, naming `docker compose --profile kb run --rm kb-import`.

### DEP-05

**A job stayed in processing and never ended.** After the online build, the tester's
job neither succeeded nor failed for more than three hours, with the worker busy.

- **Resolution:** every job ends at its time limit, 15 minutes by default, and is
  marked failed. Jobs that a stopped worker left behind are marked failed by a check
  every ten minutes ([#147], 12 December 2026). With anyio 4.17 the limit waited for
  the engine again; that is fixed ([#204], 30 December 2026), and the version is now
  pinned ([#205], 1 January 2027).
- **State:** eliminated.
- **Verified:** `test_job_fails_cleanly_before_the_hard_timeout`,
  `test_an_engine_thread_past_the_deadline_cannot_change_the_jobs_progress` and
  `test_reaper_fails_jobs_arq_will_never_finish` in
  [Application CI][ci] on `main`.

### DEP-06

**TLS and the domain were not tested.** The tester had no domain and no address for
the certificate account.

- **Resolution:** CI validates the production Compose files and Caddy configuration
  on every pull request ([#51], 16 September 2026). Section 7 was rewritten and run
  (this change; see [DEP-13](#dep-13)).
- **State:** tested.
- **Verified:** on a clean host, 1 January 2027, with Pebble, Let's Encrypt's test
  server, in Let's Encrypt's place. The shipped production configuration obtained a
  certificate, served the site over HTTPS, redirected HTTP and kept the certificate
  when the container was replaced ([run][w1], [run with the changed guide][w2]). The
  public demonstrator serves a certificate from Let's Encrypt.

### DEP-07

**The external database was not tested.** The tester had no credentials for one.

- **Resolution:** CI starts the stack against a separate database, checks that the
  bundled one never starts, and signs in ([c4772e2], 21 August 2026).
- **State:** tested. See also [DEP-20](#dep-20), [DEP-31](#dep-31) and
  [DEP-32](#dep-32).
- **Verified:** *External Database Deployment* in
  [Container Deployment Smoke][smoke] on `main`. On 1 January 2027 also with a
  database that accepts only TLS connections ([run][w2]).

### DEP-08

**Encrypted backups were not tested.** The tester had no object storage and no key.

- **Resolution:** CI dumps the database, encrypts and decrypts the dump, restores it
  into a scratch database and reads its schema version, on every pull request
  ([#51], 16 September 2026).
- **State:** tested. See also [DEP-28](#dep-28).
- **Verified:** *Encrypted PostgreSQL backup/restore roundtrip* in
  [Container Deployment Smoke][smoke] on `main`, and the
  [restore drill](backup-restore-drill-2026-08-17.md) with the real bucket.

### DEP-09

**cBioPortal's validation was skipped.** `validateData.py` is not in this repository,
so the test was skipped without `CBIO_VALIDATE_DATA`.

- **Resolution:** CI runs cBioPortal's own validator against a generated study on
  every pull request ([#51], 16 September 2026). Since cBioPortal's repositories
  closed, it comes from their official image, pinned by digest ([#190],
  25 December 2026).
- **State:** tested.
- **Verified:** *Validate a generated study with cBioPortal validateData.py* in
  [Application CI][ci] on `main`: one test run, none skipped.

## Found when we followed the guide

### DEP-10

**Every command stopped for two settings the guide named later.** The production
files require `DOMAIN` and `ACME_EMAIL`. The guide first named them in section 7, and
`.env.example` not at all, so section 4 stopped with
`required variable DOMAIN is missing a value`.

- **Resolution:** both are in section 2's table and in `.env.example` (this change).
- **State:** eliminated.
- **Verified:** reproduced with the old guide ([run][w1]); sections 2 to 7 then ran
  from the changed guide's own commands ([run][w3]).

### DEP-11

**The first command needed an image nothing had built.** `kb-import` stopped with
`pull access denied for metaharmonizer-api`. The README, SETUP.md and this document
gave the same order.

- **Resolution:** `kb-import` builds the image when it is missing (this change).
- **State:** eliminated.
- **Verified:** reproduced with the old files ([run][w1]). With the change, tested on
  six Compose releases from 2.20.2 to 5.8.1: the image is built when it is missing,
  and is neither rebuilt nor relabelled when it exists, so the production tools are
  not affected ([run][w2]). CI now builds the image this way in
  *External Database Deployment*.

### DEP-12

**The site was public before it had an administrator.** Section 5 opened it and
section 6 created the administrator. The first account on an empty database becomes
administrator, so a stranger could take the instance in between.

- **Resolution:** the public web server starts only in section 7, after the
  administrator exists (this change).
- **State:** eliminated for a new installation.
- **Verified:** with the old guide, an address outside the allowed domains registered
  and became administrator ([run][w1]). With the changed guide, ports 80 and 443
  refuse connections until section 7 ([run][w3]).

### DEP-13

**DNS and firewall conditions were missing, and a failed certificate had no remedy.**
The guide did not say that the DNS record must exist before Caddy first starts, how
to check it, or how to see and correct a failure. It also offered a plain
`http://<host>` address, which the production files do not serve.

- **Resolution:** section 7 lists what to prepare, how to check it, the messages a
  failure logs with the remedy for each, and Let's Encrypt's limits (this change).
  It says that a site only your own network can reach needs another certificate,
  which this repository does not set up.
- **State:** documented.
- **Verified:** a first start without the record, then the record and the guide's
  command, gave a certificate within seconds ([run][w3]). Let's Encrypt's staging
  server gave the messages for a missing record, a private address, closed ports and
  another server on the port, and refused `ops@example.org` ([run][w1], [run][w2],
  [run][t17]). The other messages come from Let's Encrypt's source code.

### DEP-14

**The bundle build failed on a current Linux and fetched unused GPU packages.** Ubuntu
24.04 refuses `pip install` outside a virtual environment, which the guide did not
mention. On Linux the command also installed 4.3 GB of GPU packages, 6.5 GB in all
instead of 1.7 GB.

- **Resolution:** section 3 creates a virtual environment and uses
  `scripts/install_backend_cpu.sh`, which installs the CPU build of PyTorch. That
  build exists only for Python 3.12, so the section names that version. It also
  keeps the offline setting in section 2's `.env` out of the build, which would stop
  it (this change).
- **State:** eliminated.
- **Verified:** reproduced in an empty Ubuntu 24.04 ([run][w1]). There the changed
  section ran from its own commands ([run][w3]). With section 2's `.env` in the same
  checkout, the build stopped without the line for the offline setting and ran to the
  end with it ([run][w4]).

### DEP-15

**The bundle build failed its own check after hours.** Followed exactly, the build of one
ontology ran for 58 minutes and ended with `incomplete KB`. The engine saved the corpora in
its own default folder, while the check, and the application, read `backend/data`. The
guide did not name the variable that makes them agree; CI sets it. The check came with
[#51].

- **Resolution:** `build_kb` and `package_kb` use the application's folder unless told
  otherwise (this change).
- **State:** eliminated.
- **Verified:** reproduced with the old scripts ([run][w1]). Section 3's commands then
  made a complete bundle, and section 4 installed it ([run][w3]). That run started from
  the published ontologies, which leaves out the hours of downloading and embedding.
  `test_corpora_are_built_and_packaged_where_the_app_reads_them` fails without the change.

### DEP-16

**Nobody but the first administrator could sign in.** People must confirm their
address by email first, and an administrator's approval does not replace that. The
sender the application ships with reaches only the owner of the Resend account, and
the guide did not say so.

- **Resolution:** section 2 lists `EMAIL_FROM`. Section 7 says how to verify a domain,
  how to check delivery, what each log message means, how to get a missing email sent
  again, and how to create accounts without email (this change).
- **State:** documented. The application needs an email provider for people to
  register themselves.
- **Verified:** without a key, a registered and approved account was refused with
  `EMAIL_NOT_VERIFIED`, and an account made with the guide's command could sign in
  ([run][w1], [run][w2]). Delivery to a real inbox was not tested: it needs a Resend
  account and a domain.

### DEP-17

**The settings file said email links are in the log.** `.env.example` told developers
to read the links there. The log says only that no email was sent.

- **Resolution:** the comment says what happens (this change).
- **State:** eliminated.
- **Verified:** after a registration and an approval without a key, the log held two
  such messages and no link ([run][w1]).

### DEP-18

**The advice on secrets failed on Ubuntu and allowed unusable passwords.** The command
for `JWT_SECRET` calls `python`, which Ubuntu 24.04 does not have. In a
`POSTGRES_PASSWORD`, an `@` or a `%` can break the connection URL built from it, and
Compose replaces a `$` and the word after it. The copied `.env` was readable by every
user of the host.

- **Resolution:** the guide, `.env.example` and the API's error messages give
  `openssl rand -hex 32`. The guide says why to keep to letters and digits, and sets
  the file's mode to 600 (this change).
- **State:** eliminated.
- **Verified:** an empty Ubuntu 24.04 has no `python` ([run][w1]). The changed guide's
  commands produced working secrets ([run][w3]). The effect of `@` and `%` was checked
  by parsing such URLs.

### DEP-19

**The health checks misled and hid the reason for a failure.** The guide expected every
container to be healthy, but the web server reports no health. It checked the API
before it was ready, with an option that hides the answer when something is wrong.

- **Resolution:** the start command waits until the services are healthy, and the check
  prints which part is not ready (this change).
- **State:** eliminated.
- **Verified:** on six Compose releases from 2.20.2 to 5.8.1 ([run][w2]).

### DEP-20

**The managed-database steps started the site too early and rejected common URLs.** The
subsection in section 2 started the whole site before its later sections. A URL copied
from a provider's console fails with `No module named 'psycopg'` or
`unexpected keyword argument 'sslmode'`.

- **Resolution:** the subsection now only changes `.env`, and says how to write the URL
  (this change).
- **State:** the order is eliminated; the URL form is documented.
- **Verified:** both errors, and both accepted forms, against a database that accepts
  only TLS connections ([run][w2]).

### DEP-21

**Studies named the published knowledge base even when another was installed.** They
record `KB_BUNDLE_SHA256` from `.env`. The importer does not compare that value with a
bundle placed on the host by hand.

- **Resolution:** section 3 says to set it to the installed bundle's checksum (this
  change).
- **State:** documented.
- **Verified:** by reading `backend/app/main.py` and `backend/scripts/seed_kb.py`.

### DEP-22

**The account command kept running old code after an upgrade.** The `seed` service had
an image of its own, which no upgrade rebuilds.

- **Resolution:** it uses the API's image (this change).
- **State:** eliminated.
- **Verified:** on six Compose releases from 2.20.2 to 5.8.1, without a second image
  ([run][w2]).

## Found in the application and the tools around it

### DEP-23

**The log held part of each new password's hash.** The breach check sends the first five
characters of the password's SHA-1 hash, and the HTTP client logged that address at
every sign-up and password reset.

- **Resolution:** the address is no longer logged. A breach check that fails is logged
  with its reason ([#207], 1 January 2027).
- **State:** eliminated.
- **Verified:** `test_failed_breach_check_is_logged_without_the_password_hash` in
  [Application CI][ci2] on `main`.

### DEP-24

**The disk requirement was too low.** The guide asked for about 15 GB. A first
installation peaked at 22.7 GB and settled at 12.7 GB ([run][disk], 1 January 2027).

- **State:** open.

### DEP-25

**A release cannot be installed once the knowledge base is rebuilt.** Each rebuild
replaces the only published copy, `kb-latest`, so the checksum an older release expects
no longer matches.

- **State:** open.

### DEP-26

**The knowledge-base timer ignores the installed release.** It takes the checksum from
this repository's `main` branch, whatever release the host runs
(`scripts/deploy_kb_bundle.sh`).

- **State:** open.

### DEP-27

**The upgrade tool refuses tagged releases.** It accepts only the newest commit on `main`
(`scripts/deploy_revision.sh`).

- **State:** open.

### DEP-28

**Backups hold only the database.** After the loss of the host the uploaded files are
gone, so no study's harmonized table, cBioPortal files or labeled data can be exported.

- **State:** open.

### DEP-29

**Guest access is on by default.** Anyone who can reach a new instance can use it without
an account.

- **State:** open.

### DEP-30

**Two scripts check the public demonstrator.** Unless told otherwise,
`scripts/registration_mode.sh` and `scripts/production_report.py` check
metaharmonizer.online instead of the instance they run on.

- **State:** open.

### DEP-31

**Monitoring fails with a managed database.** `scripts/production_report.py check` stops
with an error, because it queries the bundled database container ([run][w2]).

- **State:** open.

### DEP-32

**The backup service starts an unused database.** With a managed database, the shipped
service starts an empty copy of the bundled one ([run][w2]).

- **State:** open.

### DEP-33

**The shipped services expect another folder.** They run in
`/home/ubuntu/metaHarmonizer`, but section 2 creates `MetaHarmonizerApp`. Installed as
section 8 says, the knowledge-base timer fails with `status=200/CHDIR` ([run][w1]).

- **State:** open.

### DEP-34

**The developer setup downloaded no knowledge base.** SETUP.md's steps for running
without Docker call `scripts.seed_kb`, which does not read `.env`. It stopped with
`bundle not found`.

- **Resolution:** the command passes it the values in `.env` (this change).
- **State:** eliminated.
- **Verified:** both commands on a developer's PC, 1 January 2027. The old one stopped;
  the changed one started the download that `.env` names.

### DEP-35

**Every deployment is rolled back without a federation key.** When an https instance has
no `FEDERATION_PRIVATE_KEY`, which is optional, the audit at the end of a deployment
fails and the upgrade tool restores the previous version. After a release with a
database change it restores nothing and leaves the site stopped.

- **State:** open.

### DEP-36

**The log keeps uploaded values.** In every job the engine writes most of the values it
maps to an ontology, and in some jobs column names, to the worker's log and to a file in
the container. They stay until the container is replaced, even after a guest has left
([run][w3]).

- **State:** open.

### DEP-37

**Every job leaves a result file behind.** The engine writes the study's column names and
mappings to `/app/data/schema_mapping_eval` in the worker's container ([run][w3]).
Nothing in the application removes the file, not even when the study is deleted.

- **State:** open.

### DEP-38

**Error reports contain email addresses and links.** With `SENTRY_DSN` set, an email that
cannot be sent puts the person's address, name and the complete link into the report to
Sentry ([run][w3]). A password-reset link works for 30 minutes.

- **State:** open.

### DEP-39

**A Gemini key enables a function that always fails.** With `GEMINI_API_KEY` set, the
application offers an LLM rematch, but the engine needs a client library that this
repository does not install ([run][w3]).

- **State:** open.

### DEP-40

**Sessions that expire are never deleted.** The nightly cleanup deletes only sessions that
were ended. One that expires keeps its IP address and browser name.

- **State:** open.

### DEP-41

**A database newer than PostgreSQL 17 cannot be backed up.** The image's `pg_dump` is
version 17 and refuses newer servers. Every upgrade starts with a backup, so it stops
too. The guide did not name a version.

- **Resolution:** the managed-database subsection names version 17 as the newest (this
  change).
- **State:** documented.
- **Verified:** with a PostgreSQL 19 server on a clean host, 1 January 2027 ([run][t17]).

### DEP-42

**The log hides why an email was refused.** An unverified sender, a revoked key and a
used-up quota need different remedies, but several of them give the same line.

- **State:** open.

## Other findings of the September 2026 review

**Downloads on the demonstrator failed.** The export page used plain links, which do
not carry the sign-in token, so the server answered 401. Downloads now go through the
signed-in client ([#51], 16 September 2026). An end-to-end test in CI downloads a
harmonized file.

**The repository could not be transferred to a personal account** that already owned a
fork. It was transferred to the `sehyunohlab` organisation on 17 September 2026.

**Production check.** Revision `41ecade` was deployed on 16 September 2026 after an
encrypted backup. `/healthz` and `/readyz` were healthy, the knowledge-base check passed
for all three ontologies, and the production audit passed 19 workflows.

[#51]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/51
[#94]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/94
[#147]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/147
[#190]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/190
[#204]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/204
[#205]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/205
[#207]: https://github.com/sehyunohlab/MetaHarmonizerApp/pull/207
[c4772e2]: https://github.com/sehyunohlab/MetaHarmonizerApp/commit/c4772e2
[ci]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53123798151
[ci2]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53146278998
[smoke]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53124476531
[kb1]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/47421929751
[w1]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53131689844
[w2]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53134562084
[w3]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53140688997
[w4]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53152557654
[t17]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53149234701
[disk]: https://github.com/sehyunohlab/MetaHarmonizerApp/actions/runs/53130623190
