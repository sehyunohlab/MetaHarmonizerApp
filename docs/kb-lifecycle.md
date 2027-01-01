# KB lifecycle: build → publish → consume → refresh

The engine's knowledge base (FAISS + SQLite indexes over NCIt / UBERON / MONDO /
EFO / SNOMED CT) and the embedding models are large and built **out-of-band**, then shipped as
one offline bundle (`kb_offline_bundle.tar.gz`). Running instances **seed** that
bundle — they never build it.

The exact maintainer order is `build_kb` → `build_kb --fields` →
`warm_schema_cache` → `package_kb`. Packaging is fail-closed: it will not
publish a bundle missing a required corpus, FAISS index/ID sidecar, engine
database, embedding model, or schema cache. Import validates the archive before
extraction and verifies the installed assets afterward.

## What the KB holds

- **The engine's own corpora**, routed by field name in any target schema:
  NCIt Neoplasm (disease), NCIt Pharmacologic Substance (treatment), UBERON
  (body site), and EFO (phenotype, carried forward).
- **Per-field corpora** of the target schemas' data dictionaries
  (`app/engine_adapter/_field_corpora.py`), the lab's design: each dictionary
  field's `dynamic.enum` roots (descendants or children) and listed ontology
  terms, one *unit* per root or per ontology's listed terms, shared by every
  field and schema that names it. A field is mapped against each of its units
  and the candidates are merged by score (the engine's `merge_match_results`).
  Units are optional at runtime: until the KB holds a field's units, the field
  keeps its engine corpus or the value dictionary. Ontologies the engine cannot
  fetch at the vendored commit (such as HANCESTRO) and obsolete roots are
  left out.

## Refresh pipeline (`.github/workflows/kb-refresh.yml`)

Runs on **ephemeral GitHub runners** (manual `workflow_dispatch` or a quarterly
cron). Nothing runs on your laptop or the prod server — the runners fetch,
build, compress, upload, then are destroyed. The jobs, each under GitHub's
6-hour job limit, hand a packaged checkpoint on as a workflow artifact; when the
per-field corpora do not all fit in `fields`, `fields-more` continues from the
units it built:

```mermaid
flowchart LR
  subgraph R["GitHub runners (ephemeral VMs)"]
    B["build\nengine corpora"] -->|kb-base checkpoint| F["fields\nper-field corpora"]
    F -->|kb-fields-partial| M["fields-more\nremaining units"]
    F -->|kb-fields| P["publish\ngraft EFO · package · benchmark"]
    M -->|kb-fields| P
  end
  NCI["NCI EVSREST"] --> B & F & M
  OLS["OLS4 / EBI"] --> B & F & M
  HF["HuggingFace models"] --> B
  P --> REL["Releases kb-(checksum) and kb-latest\n(bundle parts + parts list + sha256)"]
  P --> PR["PR: bump KB_BUNDLE_SHA256"]
```

- **Downloads / requests** happen on the runners: NCIt via EVSREST, UBERON and
  MONDO via OLS4, models from HuggingFace (+ optional `UMLS_API_KEY` secret for
  synonym enrichment — base corpora fetch key-free). A unit's fetch is retried,
  since NCI EVSREST and OLS4 fail transiently.
- **Tar / compress** via `package_kb` → `kb/kb_offline_bundle.tar.gz`.
- **Publish** (`scripts/publish_kb_release.sh`) as GitHub Release assets, in
  parts under the 2 GiB asset limit (`kb_offline_bundle.tar.gz.part00`, …,
  listed in order by `kb_offline_bundle.tar.gz.parts`) with
  `kb_offline_bundle.sha256`, the whole bundle's checksum. Every bundle goes
  into two releases:
  - `kb-<first 12 characters of the checksum>` is the bundle's own and never
    changes again, so every version of the app can install the bundle it pins.
    Don't delete one: the versions that pin it could no longer be installed.
  - `kb-latest` always holds the newest bundle. The next refresh builds on it,
    and deployed tools from before bundles had their own releases install it.

  A PR then bumps `KB_BUNDLE_SHA256` on top of the
  latest `main`; if `main` changed `.env.example` near that line since the run
  started, the run fails and names the checksum to pin on `main` by hand. Production
  installs the new bundle only after that PR is merged: its hourly updater takes
  the expected checksum from `main`, not from the release. If the bundle then
  fails validation, or the switch is interrupted, the updater switches API/worker
  back to the previous volumes. A bundle that failed validation is not downloaded
  again: each later run fails with that reason until `main` pins another bundle
  (`KB_DEPLOY_FORCE=1` retries it). When GitHub won't let Actions open the PR,
  an issue that emails the maintainers links to it instead. A maintainer
  opening the PR confirms it, and it merges itself once the required checks
  pass (see
  [Automation pull requests](release-process.md#automation-pull-requests)).
- **Report** in the GitHub Actions summary: per-corpus rows, added/removed IDs,
  relabeled IDs, and before/after mapping-quality metrics. The same evidence,
  including affected ID lists, is retained for 90 days as JSON/CSV artifacts.

The cold ontology build is inherently compute- and network-heavy. Historical
clean runs of the engine corpora took about 3 hours 20 minutes; the per-field
corpora (NCIt *Disease or Disorder*, MONDO, NCIt *Drug, Food, Chemical or
Biomedical Material*, …) take hours more in their own job. That cost belongs to
the quarterly maintainer workflow, never to deployment or a user's first task.
The workflow exposes `reuse_run_id` so a failed run resumes from that run's
latest checkpoint: its field-corpora checkpoint (only `publish` reruns), its
partial one (`fields` continues with the units not built yet, then `publish`),
else its engine-corpora one (`fields` and `publish` rerun).

Two more inputs serve a manual run. `fields_only` rebuilds only the per-field
corpora, on the published bundle's engine corpora, skipping the 3-hour
`build` (for a change to a schema's data dictionary). `dry_run` builds and
benchmarks but publishes nothing: the candidate bundle is kept as the
`kb-candidate-<run>` artifact for 7 days.

The push trigger runs the workflow after an engine upgrade or a schema
dictionary change merges, and it refreshes only if the upgrade changed upstream
code the KB build depends on (a full refresh) or a `*_schema.csv` dictionary
changed (the per-field corpora only). An auto-merge by Confirm Automation PR
starts no push workflows, so that workflow starts the run with `compare_to`,
the commit before the merge, which decides the same way. A failed run started
that way, or by the quarterly schedule, opens an issue assigned to the
maintainers (see [release process](release-process.md#2-open-and-review-a-pull-request)).

## Consume (every instance, local or prod)

```
docker compose --profile kb run --rm kb-import   # download the bundle KB_BUNDLE_SHA256 names + verify it + seed volumes
docker compose up --build                        # api/worker load the KB + models offline (HF_HUB_OFFLINE=1)
```

The import command runs `scripts.kb_probe` for disease/NCIt, bodysite/UBERON,
and treatment/NCIt. `/readyz` reports `ontology_kb=ok` only after the same
contract passes. While the schema model is missing, every submission receives
HTTP 503 before upload; while only the ontology assets are missing, `both` and
`ontology` submissions receive HTTP 503 and schema-only submissions still run.
The worker repeats the check for jobs inserted outside the API.

The bundle is a **point-in-time snapshot**; studies are stamped with the
schema/ontology version they were harmonized against (`SchemaVersion` /
`OntologySnapshot`) so results stay reproducible even after a later refresh.
Learned decisions live in PostgreSQL and are not replaced by a bundle refresh.
The impact report identifies removed or relabeled ontology IDs that may require
an administrator to review corresponding learned targets.
