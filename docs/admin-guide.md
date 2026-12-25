# Administrator guide

For administrators of a MetaHarmonizer deployment. Curator tasks (upload,
mapping review, ontology, export) are in the [curator guide](curator-guide.md);
host and server operations are in
[production operations](production-operations.md).

Everything here is reached from **Admin** in the header, which is visible only
to accounts with the `admin` role. The console has five tabs.

| Tab | What it controls |
| --- | --- |
| Users & access | Who can sign in, and with what role |
| Schema versions | Which target schema studies are mapped against |
| Aliases | Column-name synonyms used during schema matching |
| Knowledge | Promoting curator decisions into shared rules |
| Federation | Exchanging curated knowledge with another deployment |

---

## 1. Users & access

Lists every account with its role, status, and last activity.

- **Approve / Reject** — clears a pending registration, or refuses it. Whether
  an account arrives pending depends on `ALLOWED_EMAIL_DOMAINS`: a matching
  domain is auto-approved, anything else waits here. See
  [DEPLOY.md](../DEPLOY.md) for setting that value.
- **Change role** — moves an account between `curator` and `admin`, after you
  confirm the change.
- **Approve admin / Reject admin** — a second administrator must confirm a
  promotion to `admin`. This is deliberate: it means one compromised account
  cannot quietly grant itself full control.
- **Activate / Deactivate** — suspends an account without deleting it or its
  studies. Use this rather than deletion when someone leaves.
- **Force logout** — revokes that user's sessions and personal API tokens
  immediately. Use it when a laptop is lost or a role is reduced. A password
  reset does the same.

Closing registration entirely is a server action, not a console one:

```bash
scripts/registration_mode.sh close --domains "example.org,partner.org"
scripts/registration_mode.sh status
```

Closing stops new self-registrations being approved. It does not disable
existing accounts — deactivate those individually.

## 2. Schema versions

A schema version is the target vocabulary studies are mapped onto. Each study
records the version it used, so results stay reproducible after an update.

- **Upload & promote** registers a new version and makes it the default for new
  studies.
- **Diff** compares two versions and shows added, removed, and changed fields.
  Read this before promoting; a removed field silently changes what future
  studies can map to.
- **Make current** makes another version the default for new studies. Existing
  studies keep the version they were mapped with.

The console asks you to confirm before a version becomes the default.
Promotion affects only new runs. Re-mapping an existing study against a newer
version means running it again.

## 3. Aliases

Aliases are column-name synonyms. When a source table calls a column `AGE_D`
and the target schema calls it `age_at_diagnosis`, an alias connects them so
schema matching finds it.

- **Add entry** records a synonym for a target field.
- **Remove** deletes a custom alias. Built-in aliases shipped with the schema
  cannot be deleted, only overridden.
- **Export** downloads either the full dictionary (built-in plus custom) or only
  the custom additions. Export the custom set before a migration — it is the
  part that is yours.

Aliases influence matching for subsequent runs. They do not retroactively change
studies already mapped.

## 4. Knowledge — learned decisions

When curators accept or reject the same mapping repeatedly, that agreement is a
candidate rule. Learned decisions are **scoped by target schema** so rules
promoted for one standard (e.g. `cbioportal`) never leak into another (e.g.
`gdc` or `cmd`). This tab promotes those candidates into shared rules applied to
future studies.

- **Accepted mappings** / **Rejected mappings** — candidates awaiting review,
  with how many curators agreed.
- **Promote** applies the rule globally to future studies. A shared rule holds
  one decision per source, so a batch that selects two candidates for the same
  source with different decisions or targets is rejected and lists the
  conflicting sources; promote one of them.
- **Dismiss** removes a candidate without promoting it.
- **Promoted globally** lists active rules; **unpromote** stops one being
  applied.

Promotion is intentionally manual. A rule that is popular is not automatically
correct, and promoting one changes results for every curator, so review the
agreement count before promoting. The console asks you to confirm each
promotion.

## 5. Federation

Federation exchanges curated knowledge — not study data — with another
deployment.

- **Public key** is this deployment's identity. The other side needs it to
  verify what you send.
- **Export** produces a signed bundle of shareable curated knowledge.
- **Import** accepts a bundle from another deployment. It does not apply
  automatically: it lands in a queue.
- **Approve / Reject** each import after review. Approving merges the incoming
  knowledge; rejecting discards it. A rejected record is not blocked for good:
  a later bundle from the same deployment stages anything not yet approved.

Nothing crosses a deployment boundary without an administrator approving it on
the receiving side.

---

## 6. How ontology terms are updated

Ontology *corpora* are built into the knowledge-base bundle rather than fetched
per run, which is what makes a mapping reproducible.

| Corpus | Source | Refreshed |
| --- | --- | --- |
| NCIt disease | NCI EVS REST | Quarterly, automatically |
| NCIt treatment | NCI EVS REST | Quarterly, automatically |
| UBERON body site | OLS4 | Quarterly, automatically |
| Per-field corpora of the schemas' data dictionaries (NCIt branches and terms, MONDO, UBERON terms, SNOMED CT terms) | NCI EVS REST, OLS4 | Quarterly, automatically |
| EFO phenotype | Supplied corpus | Carried forward unchanged |

The refresh runs on the first day of January, April, July, and October at 03:00
UTC. It rebuilds the corpora, benchmarks the new bundle against the previous
one, and **republishes only if accuracy has not regressed** and the new bundle
is a superset. A refresh that loses accuracy fails instead of shipping.
The refresh also runs after an engine upgrade or a change to a target schema's
data dictionary is merged, if that changed what the KB is built from; a
dictionary change rebuilds only the per-field corpora.

To refresh sooner, run the *Knowledge Base Refresh* workflow manually. Full
detail, including the accuracy thresholds, is in
[kb-lifecycle.md](kb-lifecycle.md).

### Outbound NCI EVS lookups & strict no-egress mode

Value-to-ontology mapping runs strictly offline against the local pre-indexed
FAISS/SQLite knowledge base. During Stage-2 schema mapping, live lookups against
the public NCI EVS REST API (`api-evsrest.nci.nih.gov`) are disabled by default
in the vendored engine and can be strictly blocked at two levels:

- **Instance-wide (`NCI_OFFLINE_ONLY=true`)**: turns the engine's NCI EVS
  matcher off for every run, so no request reaches NCI EVS (cached NCI hits
  are not used either), and skips startup NCI cache warming. The Upload UI
  reflects this status automatically.
- **Per-run (`no_egress=true` / Upload UI toggle)**: curators can opt into
  strict no-egress mode per study even on instances where global offline mode is
  not enforced.

For public deployments supporting reviewer/guest evaluation without accounts,
anonymous sessions (`ANONYMOUS_ACCESS_ENABLED=true`) run isolated ephemeral
workspaces with conservative caps (`ANONYMOUS_MAX_UPLOAD_MB=5`,
`ANONYMOUS_MAX_UPLOAD_ROWS=500`, `ANONYMOUS_MAX_ACTIVE_JOBS=1`,
`ANONYMOUS_MAX_STUDIES=3`, `RATE_LIMIT_GUEST=120`) and automatic 24-hour purge
(`ANONYMOUS_SESSION_TTL_HOURS=24`, the lifetime the UI tells guests) via the
retention job. Set `ANONYMOUS_ACCESS_ENABLED=false` to disable no-login access
on private deployments; the sign-in page then hides **Try without an account**.

### Which fields receive ontology terms

Value-to-ontology mapping is not applied to every column — only to fields that
route to a controlled vocabulary. The current routing is listed in the
[curator guide](curator-guide.md#which-columns-produce-ontology-terms). If a
target schema names its fields differently, few columns will qualify, and the
Ontology stage will look sparse even though the run succeeded.

---

## 7. Where everything else lives

| Task | Document |
| --- | --- |
| Deploying, upgrading, environment values | [DEPLOY.md](../DEPLOY.md) |
| Backups, restore, monitoring, incidents | [production-operations.md](production-operations.md) |
| Rotating credentials | [credential-rotation.md](credential-rotation.md) |
| Knowledge-base internals and thresholds | [kb-lifecycle.md](kb-lifecycle.md) |
| Capacity limits and growth | [scaling-plan.md](scaling-plan.md) |
| Availability and support targets | [service-level-objectives.md](service-level-objectives.md) |
| Handing the deployment to someone else | [handover.md](handover.md) |
| Curator-facing workflow | [curator-guide.md](curator-guide.md) |
| Driving harmonization from an AI client | [MCP server](../mcp/README.md) |

## 8. Audit

The audit log (`audit_events`) is append-only: a database trigger rejects every
update, and every delete unless its transaction first sets the purge flag that
the nightly retention job uses. Read it from **Activity**, or from
`GET /api/v1/audit`.

| Area | Actions |
| --- | --- |
| Curation | `accept`, `reject`, `edit`, `batch_accepted`, `batch_rejected`, `llm_rematch`, `onto_accept`, `onto_reject`, `onto_edit`, `kb_apply` |
| Studies and jobs | `harmonize.completed`, `job.failed`, `job.cancelled`, `study_complete`, `study_delete` |
| Downloads | `export.downloaded` |
| Accounts and access | `auth.sign_in`, `auth.sign_in_failed`, `auth.password_reset`, `auth.session_revoked`, `token.created`, `token.revoked`, and the `admin_*` actions |
| Schema, knowledge and federation | `schema_version_*`, `schema_alias_*`, `kb_promote`, `kb_dismiss`, `kb_unpromote`, `federation_*` |
| Retention | `retention.purged` |

Each row's `details` says what acted and what changed:

- `actor_kind` is `person`, `rule` (a remembered decision, named by `rule_id`
  and `rule_scope`), `engine`, or `system` (jobs and retention). For a rule,
  the engine or a job, `actor_id` is the account the work was done for;
  retention rows have none.
- Curation rows name the mapping in `target`, and show it in `before` and
  `after`: the raw column, field and status, or for a value the field, raw
  value, term, CURIE and status. `llm_rematch` rows name only the `target`.
  `reason` is the curator's note, up to 2,000 characters. A batch writes one
  row per study, listing `mapping_ids` and each mapping's change.
- Sign-in and token rows hold only the caller's IP and the session or token id.
  Passwords, tokens and typed email addresses are never stored. A wrong
  password is recorded only for an account that could otherwise sign in
  (active, verified and approved), at most `LOGIN_MAX_FAILURES` times per
  lockout window.
- Download rows hold the export's options and the file's size and SHA-256, so
  a copy found later can be matched to its download.
- Job rows hold the job id, the attempt and, for a failure, the error code,
  but not the error text.

Guest sessions, token refreshes, sign-outs and verification resends are not
recorded. Older rows may lack these details.

The deploy check (`backend/scripts/production_audit.py`) signs in as two
accounts at `deploy-check.example.com`, an admin and a curator. Each run gives
them a new address and password, and they stay disabled between deploys.
Nobody can register at that domain. Their rows carry `details.test = true`.
The Activity page still shows them, so filter them out when you query the
table. Rows from the deleted accounts `Production Audit Admin` and
`Production Audit Curator` come from earlier deploy checks.

Audit events are retained for 365 days (`RETENTION_AUDIT_DAYS`; `0` keeps them
forever). The nightly retention job then deletes them and records the counts
of everything it deleted in a `retention.purged` row.
