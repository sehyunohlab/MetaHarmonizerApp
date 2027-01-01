# MetaHarmonizerApp

[![Application CI](https://github.com/sehyunohlab/MetaHarmonizerApp/actions/workflows/ci.yml/badge.svg)](https://github.com/sehyunohlab/MetaHarmonizerApp/actions/workflows/ci.yml)
[![Security Gates](https://github.com/sehyunohlab/MetaHarmonizerApp/actions/workflows/security.yml/badge.svg)](https://github.com/sehyunohlab/MetaHarmonizerApp/actions/workflows/security.yml)
[![Container Smoke](https://github.com/sehyunohlab/MetaHarmonizerApp/actions/workflows/deploy-smoke.yml/badge.svg)](https://github.com/sehyunohlab/MetaHarmonizerApp/actions/workflows/deploy-smoke.yml)
[![License](https://img.shields.io/github/license/sehyunohlab/MetaHarmonizerApp)](LICENSE)

MetaHarmonizerApp is a human-in-the-loop platform for harmonizing heterogeneous
patient/sample-level metadata into standardized, ontology-grounded schemas.
MetaHarmonizerApp runs [MetaHarmonizer](https://github.com/shbrief/MetaHarmonizer): 
briefly, it applies multi-staged mapping modules at the schema and value levels
(SchemaMapper and OntologyMapper, respectively). 

**Public Deployment:** [metaharmonizer.online](https://metaharmonizer.online)

## Features

- Try immediately without an account in an isolated 24-hour guest workspace with
  one-click executable de-identified public samples, or sign in for persistent
  workspaces and team curation memory.
- Standardize input metadata to pre-defined (OmicsMLRepo cBioPortal, cBioPortal
  clinical attributes, GDC, curatedMetagenomicData) or admin-uploaded schemas,
  with custom alias merging.
- Normalize values against local pre-indexed ontology snapshots (NCIt, UBERON,
  MONDO, EFO, SNOMED CT) with strict no-egress / offline NCI EVS mode.
- Review low-confidence mappings in rank-stable, risk-prioritized grouped schema
  and ontology queues.
- Reuse target-schema-scoped personal curator decisions and promote reviewed
  decisions to a shared layer.
- Export harmonized CSV, cBioPortal clinical files / validateData.py study ZIPs,
  standardized **SSSOM 1.0 TSV** mapping sets with SEMAPV justifications, JSON
  audit reports, and provenance-annotated labeled datasets (`decision_source`,
  `ontology_version`, optional `human_only` filter).
- Run asynchronous jobs with bounded retries, queue backpressure, and live progress.
- Preserve reproducibility through schema versions, ontology snapshot hashes,
  vendored engine commit pins (`ENGINE_REF`), and append-only audit history.

## Architecture

<a href="docs/architecture.md">
    <img src="docs/architecture-overview.svg" alt="MetaHarmonizer production architecture showing the curator request path, queued ML execution, durable state, engine boundary, external providers, and encrypted backups">
</a>

PostgreSQL is the durable source of truth. Redis holds reconstructable queue,
progress, rate-limit, and activity state. Long-running model execution is
bounded and queued, while curator review remains synchronous. The public
deployment stores study files, the versioned knowledge base, and model caches on
persistent host volumes; R2 stores encrypted PostgreSQL backups only.

The API and worker access the upstream
[MetaHarmonizer engine](https://github.com/shbrief/MetaHarmonizer) exclusively
through `backend/app/engine_adapter/`. CI enforces this boundary so application
code depends on a stable adapter protocol rather than upstream implementation
details. The current deployment is portable but not highly available because
the host, Caddy, PostgreSQL, Redis, API, and worker share one failure domain.

See the [detailed architecture](docs/architecture.md) for trust boundaries,
module ownership, consistency rules, deployment constraints, decision records,
and delegated scaling work.

## Technology

| Layer | Components |
|---|---|
| Frontend | React 18, TypeScript, Vite, Tailwind CSS, TanStack Query |
| API | FastAPI, Pydantic, SQLAlchemy async, Alembic |
| Data | PostgreSQL 16, Redis 7, arq |
| ML | MetaHarmonizer, Sentence Transformers, FAISS, optional Gemini |
| Operations | Docker Compose, Caddy, GitHub Actions, systemd adapters |

## Quick Start

Prerequisites: Docker Engine with Compose, approximately 15 GB free disk, and
8 GB RAM.

```bash
git clone https://github.com/sehyunohlab/MetaHarmonizerApp.git
cd MetaHarmonizerApp
cp .env.example .env
```

For a local evaluation, set `AUTH_MODE=none` in `.env`. For JWT authentication,
replace `JWT_SECRET` with a random value of at least 32 bytes.

```bash
docker compose --profile kb run --rm kb-import
docker compose up --build
```

Open [http://localhost:8080](http://localhost:8080). The API health endpoint is
[http://localhost:8000/healthz](http://localhost:8000/healthz), and local Swagger
documentation is available at [http://localhost:8000/docs](http://localhost:8000/docs).

The API container applies Alembic migrations during startup. See the
[local setup guide](SETUP.md) for authenticated development, native hot reload,
email configuration, reset procedures, and troubleshooting.

## Development and Testing

```bash
# Backend
cd backend
pip install -r requirements-dev.txt   # test tools, on top of requirements.txt
pytest

# Frontend
cd frontend
npm install
npm run build
npm test

# End-to-end tests against a running stack
cd e2e
npm ci
npm test
```

Protected CI validates backend and frontend tests, coverage floors, changed
dependencies, secret scanning, CodeQL, SBOM generation, non-root execution, and
runtime smoke tests. Nightly audits list known vulnerabilities in dependencies
and container images in one issue. The
[engine adapter contract](.github/workflows/engine-boundary.yml) prevents direct
upstream-engine imports outside the adapter boundary.

## Documentation

**Using the application**

- [Curator guide](docs/curator-guide.md) — upload, review mappings, confirm ontology terms, export
- [Administrator guide](docs/admin-guide.md) — users and roles, schema versions, aliases, learned decisions, federation
- [MCP server](mcp/README.md) — drive harmonization from Claude Desktop, Cursor, or VS Code

**Running it**

- [Local setup and troubleshooting](SETUP.md)
- [Production deployment and recovery](DEPLOY.md)
- [Change review and production release process](docs/release-process.md)
- [Production operations](docs/production-operations.md)
- [Knowledge-base lifecycle](docs/kb-lifecycle.md) — how ontology corpora are refreshed
- [Capacity and scaling](docs/scaling-plan.md)
- [Service-level objectives](docs/service-level-objectives.md)
- [Authority handover](docs/handover.md)

**Design and contribution**

- [Architecture](docs/architecture.md)
- [Engine adapter](backend/app/engine_adapter/README.md)
- [Load and stress testing](load/README.md)
- [Accuracy benchmarks](backend/benchmarks/README.md)
- [Licensing and cBioPortal RFC 86](docs/licensing.md)

**Operational evidence** — dated records of exercises actually run

- [Backup restore drill](docs/backup-restore-drill-2026-08-17.md)
- [Rollback drill](docs/rollback-drill-2026-08-09.md)
- [Credential rotation drill](docs/credential-rotation-drill-2026-08-09.md)
- [Operational alert drill](docs/operational-alert-drill-2026-08-19.md)
- [Capacity reports](docs/capacity-report-2026-08-15.md) ([earlier](docs/capacity-report-2026-08-13.md))
- [Schema benchmark report](docs/schema-benchmark-report-2026-08-22.md)
- [Application Note evaluation summary](backend/benchmarks/application_note/SUMMARY.md) (reproducible via `python -m scripts.eval_application_note`)
- [Deployment review resolution](docs/deployment-review-resolution.md)
- [Curator usability protocol](docs/curator-usability-protocol.md)

## Security and Data Handling

MetaHarmonizer is intended for de-identified metadata. Do not upload protected
health information, direct identifiers, secrets, or credentials. Production
deployments should use HTTPS, strong host-only secrets, restricted registration,
encrypted off-host backups, and named operators. Security reports that may
contain sensitive information should not be posted to public issues.

Operational defaults and deployment controls are documented in
[DEPLOY.md](DEPLOY.md) and [production operations](docs/production-operations.md).

Vulnerabilities should be reported through [SECURITY.md](SECURITY.md). Product
support boundaries are documented in [SUPPORT.md](SUPPORT.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md),
and [GOVERNANCE.md](GOVERNANCE.md). Notable changes are recorded in
[CHANGELOG.md](CHANGELOG.md).

## License and Acknowledgments

This project is distributed under the [repository license](LICENSE).

- [MetaHarmonizer](https://github.com/shbrief/MetaHarmonizer)
- [cBioPortal](https://www.cbioportal.org/)
- [NCI Thesaurus](https://ncithesaurus.nci.nih.gov/)
- [EBI Ontology Lookup Service](https://www.ebi.ac.uk/ols4/)
