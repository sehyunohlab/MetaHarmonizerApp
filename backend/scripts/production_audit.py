"""Self-cleaning production audit against a deployed MetaHarmonizer instance.

It signs in as two persistent accounts at ``users.DEPLOY_CHECK_DOMAIN``, an
admin and a curator. Each run enables them under a new address and password,
then disables them. Every deploy reuses them instead of creating its own, and
the audit log tags their rows ``details.test`` so readers can hide them.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import secrets
import time
import uuid
import zipfile
from dataclasses import dataclass, field

import httpx
from sqlalchemy import delete, select, text

from app.core.errors import NotConfiguredError
from app.core.federation_signing import sign_payload, verify_payload
from app.core.security import hash_password
from app.core.storage import get_storage
from app.db.models import (
    ApiToken,
    FederationImport,
    JobRun,
    LearnedDecision,
    Mapping,
    OntologyMapping,
    Study,
    User,
)
from app.db.models import Session as SessionModel
from app.repositories import learned_decisions as learned_repo
from app.repositories import users as users_repo
from app.db.session import SessionLocal


class AuditFailure(RuntimeError):
    pass


@dataclass
class AuditReport:
    passed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def pass_(self, name: str, detail: str = "") -> None:
        self.passed.append(name)
        print(f"[PASS] {name}{': ' + detail if detail else ''}", flush=True)

    def skip(self, name: str, detail: str) -> None:
        self.skipped.append(name)
        print(f"[SKIP] {name}: {detail}", flush=True)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AuditFailure(message)


def checked(response: httpx.Response, expected: int | tuple[int, ...] = 200) -> httpx.Response:
    statuses = (expected,) if isinstance(expected, int) else expected
    if response.status_code not in statuses:
        body = response.text[:500]
        raise AuditFailure(
            f"{response.request.method} {response.request.url.path} returned "
            f"{response.status_code}, expected {statuses}: {body}"
        )
    return response


async def open_audit_account(role: str) -> tuple[User, str]:
    """Enable the deploy check's ``role`` account, creating it on the first
    run. The address is new each run, so nobody can lock it out beforehand
    with failed sign-ins."""
    domain = users_repo.DEPLOY_CHECK_DOMAIN
    password = secrets.token_urlsafe(24)
    async with SessionLocal() as db:
        account = await db.scalar(
            select(User).where(User.email.like(f"{role}-%@{domain}")).order_by(User.id).limit(1)
        )
        if account is None:
            account = User()
            db.add(account)
        account.email = f"{role}-{uuid.uuid4().hex[:12]}@{domain}"
        account.name = f"Deploy check ({role})"
        account.role = role
        account.password_hash = hash_password(password)
        account.is_active = True
        account.email_verified = True
        account.approved = True
        account.admin_requested = False
        await db.flush()
        await _clear_account_state(db, account.id)
        await db.commit()
        await db.refresh(account)
    return account, password


async def close_audit_account(account_id: int) -> None:
    """Disable the account until the next deploy: no password, and nothing a
    run left on it (sign-ins, API tokens, remembered decisions)."""
    async with SessionLocal() as db:
        account = await db.get(User, account_id)
        if account is not None:
            account.is_active = False
            account.password_hash = None
        await _clear_account_state(db, account_id)
        await db.commit()


async def _clear_account_state(db, account_id: int) -> None:
    # Remembered decisions would otherwise pre-apply to the next run's first
    # upload, which the audit expects to start clean, and runs left by an audit
    # that was killed would use up the next one's job quota.
    await db.execute(delete(SessionModel).where(SessionModel.user_id == account_id))
    await db.execute(delete(ApiToken).where(ApiToken.user_id == account_id))
    await db.execute(delete(LearnedDecision).where(LearnedDecision.owner_id == account_id))
    await db.execute(delete(JobRun).where(JobRun.owner_id == account_id))


async def cleanup(
    account_ids: list[int], user_ids: list[int], study_ids: list[str], file_keys: set[str]
) -> None:
    # Disable the shared accounts first, so a failing step below can't leave
    # them able to sign in until the next deploy.
    for account_id in account_ids:
        await close_audit_account(account_id)
    async with SessionLocal() as db:
        if account_ids:
            await db.execute(
                delete(FederationImport).where(FederationImport.imported_by.in_(account_ids))
            )
        await db.execute(
            delete(LearnedDecision).where(
                LearnedDecision.source_key.like("production audit federation%")
            )
        )
        if study_ids:
            await db.execute(delete(Study).where(Study.id.in_(study_ids)))
            await db.execute(delete(JobRun).where(JobRun.study_id.in_(study_ids)))
        if user_ids:
            await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()
    for file_key in file_keys:
        get_storage().delete(file_key)


async def login(client: httpx.AsyncClient, email: str, password: str) -> dict:
    response = checked(
        await client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password, "remember": False},
        )
    )
    payload = response.json()
    require(payload.get("access_token"), "login returned no access token")
    return payload


async def run(origin: str) -> AuditReport:
    # Runs share the deploy-check accounts, so a second one refuses to start
    # while one is under way. The lock ends with this transaction or its
    # connection, so a run that dies can't leave it held.
    async with SessionLocal() as lock:
        if not await lock.scalar(
            text("SELECT pg_try_advisory_xact_lock(:namespace, 0)"), {"namespace": 0x4D41}
        ):
            raise AuditFailure("another production audit is running")
        return await _run(origin)


async def audit_federation(
    client: httpx.AsyncClient, auth: dict[str, str], admin_id: int, curator_id: int, report: AuditReport
) -> None:
    answer = await client.get("/api/v1/federation/public-key", headers=auth)
    if answer.status_code == 409 and answer.json()["error"]["code"] == NotConfiguredError.code:
        report.skip("federation", "FEDERATION_PRIVATE_KEY is not configured")
        return
    fed_key = checked(answer).json()
    require(len(fed_key.get("public_key", "")) == 64, f"federation public key invalid: {fed_key}")
    federation_key = f"production audit federation {uuid.uuid4().hex[:12]}"
    async with SessionLocal() as db:
        await learned_repo.promote(
            db,
            kind="schema",
            source_key=federation_key,
            decision="accept",
            target_field="body_site",
            admin_id=admin_id,
        )
        await db.commit()
    fed_export = checked(await client.get("/api/v1/federation/export", headers=auth)).json()
    require("payload" in fed_export and "signature" in fed_export, "federation export shape invalid")
    payload = fed_export["payload"]
    require(
        verify_payload(payload, fed_export["signature"], payload["source_instance"]),
        "federation export signature invalid",
    )
    # Import only the audit's own record. Approving the whole export would make the
    # audit account the promoter of every shared decision.
    payload["mappings"] = [
        row
        for row in payload["mappings"]
        if row["raw_key"] == federation_key
        and row["decision"] == "accept"
        and row["accepted_target"] == "body_site"
    ]
    require(len(payload["mappings"]) == 1, "shared decision missing from federation export")
    imported = checked(
        await client.post(
            "/api/v1/federation/import",
            headers=auth,
            json={"payload": payload, "signature": sign_payload(payload)},
        )
    ).json()
    require(imported["status"] == "pending", "federation import bypassed review")
    approved_import = checked(
        await client.post(
            f"/api/v1/federation/imports/{imported['id']}/approve", headers=auth
        )
    ).json()
    require(approved_import["status"] == "approved", "federation approval failed")
    async with SessionLocal() as db:
        shared = await learned_repo.lookup_batch(
            db, kind="schema", keys=[federation_key], owner_id=curator_id
        )
        require(
            shared.get(federation_key, {}).get("scope") == "shared"
            and shared[federation_key].get("target_field") == "body_site",
            "approved federation import did not reach shared KB",
        )
    invalid_import = await client.post(
        "/api/v1/federation/import",
        headers=auth,
        json={"payload": {"source_instance": "untrusted"}, "signature": "bad"},
    )
    require(invalid_import.status_code == 400, f"invalid federation import returned {invalid_import.status_code}")
    report.pass_("federation export, staged import, approval, and signature rejection")


async def _run(origin: str) -> AuditReport:
    report = AuditReport()
    admin: User | None = None
    curator: User | None = None
    extra_user_ids: list[int] = []
    study_id: str | None = None
    study_ids: list[str] = []
    file_keys: set[str] = set()
    sample = (
        "participant_id,biopsy_location,diagnosis,treatment_name\n"
        "P001,lung,CRC,chemotherapy\n"
        "P002,liver,IBD,radiotherapy\n"
        "P003,lung,CRC,chemotherapy\n"
    ).encode()

    try:
        admin, admin_password = await open_audit_account("admin")
        curator, curator_password = await open_audit_account("curator")
        async with httpx.AsyncClient(base_url=origin.rstrip("/"), timeout=180.0) as client:
            health = checked(await client.get("/healthz")).json()
            ready = checked(await client.get("/readyz")).json()
            require(health == {"status": "ok"}, f"unexpected liveness payload: {health}")
            require(ready.get("ready") is True, f"deployment not ready: {ready}")
            report.pass_("liveness and dependency readiness")

            home = checked(await client.get("/"))
            require("MetaHarmonizer" in home.text, "SPA root does not contain the app shell")
            # Browsers ignore HSTS over plain HTTP, so only an https origin must send it.
            if origin.startswith("https://"):
                require(home.headers.get("strict-transport-security"), "HSTS header missing")
            require(home.headers.get("content-security-policy"), "CSP header missing")
            report.pass_("HTTPS app shell and security headers")

            admin_login = await login(client, admin.email, admin_password)
            token = admin_login["access_token"]
            auth = {"Authorization": f"Bearer {token}"}
            me = checked(await client.get("/api/v1/auth/me", headers=auth)).json()
            require(me["id"] == admin.id and me["role"] == "admin", "admin identity mismatch")
            sessions = checked(await client.get("/api/v1/auth/sessions", headers=auth)).json()
            require(len(sessions) >= 1, "login session was not persisted")
            report.pass_("JWT login, identity, and sessions")

            config = checked(await client.get("/api/v1/config")).json()
            if config.get("llm_enabled"):
                report.pass_("LLM feature configuration")
            else:
                report.skip("Gemini LLM rematch", "GEMINI_API_KEY is not configured")

            token_created = checked(
                await client.post("/api/v1/tokens", headers=auth, json={"scope": "read"}),
                201,
            ).json()
            api_token = token_created["token"]
            token_auth = {"Authorization": f"Bearer {api_token}"}
            checked(await client.get("/api/v1/auth/me", headers=token_auth))
            listed_tokens = checked(await client.get("/api/v1/tokens", headers=auth)).json()
            require(any(row["id"] == token_created["id"] for row in listed_tokens), "API token not listed")
            checked(await client.delete(f"/api/v1/tokens/{token_created['id']}", headers=auth), 204)
            report.pass_("personal API token lifecycle")

            for path in (
                "/api/v1/schema-versions",
                "/api/v1/target-schemas",
                "/api/v1/ontology/snapshots",
                "/api/v1/admin/users",
                "/api/v1/admin/schema-versions",
                "/api/v1/admin/schema-aliases",
                "/api/v1/admin/schema-fields",
                "/api/v1/admin/schema-aliases/entries",
            ):
                checked(await client.get(path, headers=auth))
            report.pass_("schema, ontology snapshot, and admin catalog reads")

            upload = checked(
                await client.post(
                    "/api/v1/harmonize",
                    headers=auth,
                    files={"file": ("production_audit.csv", sample, "text/csv")},
                    data={"mode": "both"},
                ),
                202,
            ).json()
            study_id = upload["study_id"]
            study_ids.append(study_id)
            require(upload.get("row_count") == 3, f"upload row count wrong: {upload}")
            require(upload.get("column_count") == 4, f"upload column count wrong: {upload}")
            report.pass_("CSV upload and queued harmonization", study_id)

            deadline = time.monotonic() + 900
            status = "queued"
            while time.monotonic() < deadline:
                study_response = checked(
                    await client.get(f"/api/v1/studies/{study_id}", headers=auth)
                ).json()
                if study_response.get("file_path"):
                    file_keys.add(study_response["file_path"])
                status = study_response["status"]
                if status in {"review", "failed", "error"}:
                    break
                await asyncio.sleep(2)
            require(status == "review", f"real engine ended in status {status}")
            job = checked(await client.get(f"/api/v1/jobs/{study_id}", headers=auth)).json()
            require(job.get("state") == "succeeded", f"job state is not succeeded: {job}")
            result = checked(await client.get(f"/api/v1/harmonize/{study_id}", headers=auth)).json()
            require(result.get("total") == 4, f"engine returned wrong schema count: {result.get('total')}")
            report.pass_("real queue worker and engine completion")

            curator_login = await login(client, curator.email, curator_password)
            curator_auth = {"Authorization": f"Bearer {curator_login['access_token']}"}
            hidden = await client.get(f"/api/v1/mappings/{study_id}", headers=curator_auth)
            require(hidden.status_code == 404, f"foreign curator received {hidden.status_code}, expected 404")
            report.pass_("cross-owner study isolation")

            mappings = checked(await client.get(f"/api/v1/mappings/{study_id}", headers=auth)).json()
            require(len(mappings) == 4, f"expected 4 schema mappings, got {len(mappings)}")
            by_column = {row["raw_column"]: row for row in mappings}
            require(set(by_column) == {"participant_id", "biopsy_location", "diagnosis", "treatment_name"}, "schema output columns differ from input")
            queue = checked(await client.get(f"/api/v1/mappings/{study_id}/review-queue", headers=auth)).json()
            require("stats" in queue and "items" in queue, "review queue shape invalid")
            context = checked(
                await client.get(
                    f"/api/v1/mappings/{study_id}/columns/biopsy_location/context",
                    headers=auth,
                )
            ).json()
            require(context["distinct_values"] == 2 and context["total_rows"] == 3, f"column context wrong: {context}")
            report.pass_("schema mappings, review queue, and column context")

            mapping_id = by_column["biopsy_location"]["id"]
            checked(
                await client.post(
                    f"/api/v1/mappings/{mapping_id}/edit",
                    headers=auth,
                    json={"new_field": "notes", "note": "production audit transition"},
                )
            )
            after_out = checked(
                await client.get(f"/api/v1/ontology/mappings/{study_id}", headers=auth)
            ).json()
            stale = [
                row for row in after_out
                if row["field_name"] == "body_site" and row["raw_value"] in {"lung", "liver"}
            ]
            require(not stale, f"stale body_site rows remained after field moved out: {stale}")

            checked(
                await client.post(
                    f"/api/v1/mappings/{mapping_id}/edit",
                    headers=auth,
                    json={"new_field": "body_site", "note": "production audit rerun"},
                )
            )
            async with SessionLocal() as db:
                mapping_row = await db.get(Mapping, mapping_id)
                require(mapping_row is not None, "synthetic schema mapping disappeared")
                mapping_row.status = "pending"
                mapping_row.reviewed_at = None
                mapping_row.reviewed_by = None
                await db.execute(
                    delete(OntologyMapping).where(
                        OntologyMapping.study_id == study_id,
                        OntologyMapping.field_name == "body_site",
                        OntologyMapping.raw_value.in_({"lung", "liver"}),
                    )
                )
                await db.commit()
            cleared = checked(
                await client.get(f"/api/v1/ontology/mappings/{study_id}", headers=auth)
            ).json()
            require(
                not [
                    row for row in cleared
                    if row["field_name"] == "body_site"
                    and row["raw_value"] in {"lung", "liver"}
                ],
                "synthetic ontology rows were not cleared before acceptance test",
            )
            checked(
                await client.post(f"/api/v1/mappings/{mapping_id}/accept", headers=auth)
            )
            ontology = checked(
                await client.get(f"/api/v1/ontology/mappings/{study_id}", headers=auth)
            ).json()
            body_rows = [
                row for row in ontology
                if row["field_name"] == "body_site" and row["raw_value"] in {"lung", "liver"}
            ]
            require({row["raw_value"] for row in body_rows} == {"lung", "liver"}, f"ontology rerun missed values: {body_rows}")
            require(all(row.get("ontology_term") and row.get("ontology_id") for row in body_rows), f"ontology rerun returned uncoded rows: {body_rows}")
            report.pass_("schema acceptance reruns real ontology mapping")

            rejected_mapping = by_column["treatment_name"]
            remaining_ids = [
                row["id"]
                for row in mappings
                if row["id"] not in {mapping_id, rejected_mapping["id"]}
            ]
            batch = checked(
                await client.post(
                    "/api/v1/mappings/batch",
                    headers=auth,
                    json={"mapping_ids": remaining_ids, "action": "accepted"},
                )
            ).json()
            require(batch["updated"] == len(remaining_ids), f"batch update count wrong: {batch}")
            rejected = checked(
                await client.post(
                    "/api/v1/mappings/batch",
                    headers=auth,
                    json={"mapping_ids": [rejected_mapping["id"]], "action": "rejected"},
                )
            ).json()
            require(rejected["updated"] == 1, f"batch rejection count wrong: {rejected}")
            final_mappings = checked(
                await client.get(f"/api/v1/mappings/{study_id}", headers=auth)
            ).json()
            final_by_column = {row["raw_column"]: row for row in final_mappings}
            require(final_by_column["treatment_name"]["status"] == "rejected", "batch rejection did not persist")
            require(
                all(
                    row["status"] == "accepted"
                    for name, row in final_by_column.items()
                    if name != "treatment_name"
                ),
                "batch acceptance did not persist",
            )
            report.pass_("schema edit, batch approval, and batch rejection persistence")

            search = checked(
                await client.get("/api/v1/ontology/search", params={"query": "lung", "limit": 5})
            ).json()
            require(search and any(row.get("ontology_id") for row in search), "ontology search returned no coded results")
            suggestions = checked(
                await client.post(f"/api/v1/ontology/suggest/{study_id}", headers=auth)
            ).json()
            require("suggestions" in suggestions, "ontology suggestion payload invalid")
            ontology = checked(
                await client.get(f"/api/v1/ontology/mappings/{study_id}", headers=auth)
            ).json()
            for row in ontology:
                if row.get("ontology_term"):
                    checked(
                        await client.post(
                            f"/api/v1/ontology/mappings/{row['id']}/accept",
                            headers=auth,
                        )
                    )
            report.pass_("ontology search, suggestions, and curation")

            second_upload = checked(
                await client.post(
                    "/api/v1/harmonize",
                    headers=auth,
                    files={"file": ("production_audit_repeat.csv", sample, "text/csv")},
                    data={"mode": "both"},
                ),
                202,
            ).json()
            second_id = second_upload["study_id"]
            study_ids.append(second_id)
            deadline = time.monotonic() + 900
            second_status = "queued"
            while time.monotonic() < deadline:
                second_study = checked(
                    await client.get(f"/api/v1/studies/{second_id}", headers=auth)
                ).json()
                if second_study.get("file_path"):
                    file_keys.add(second_study["file_path"])
                second_status = second_study["status"]
                if second_status in {"review", "failed", "error"}:
                    break
                await asyncio.sleep(2)
            require(second_status == "review", f"repeat harmonization ended in {second_status}")

            repeated_mappings = checked(
                await client.get(f"/api/v1/mappings/{second_id}", headers=auth)
            ).json()
            repeated_by_column = {row["raw_column"]: row for row in repeated_mappings}
            require(
                repeated_by_column["biopsy_location"]["status"] == "accepted"
                and repeated_by_column["biopsy_location"]["curator_field"] == "body_site",
                f"learned schema edit was not applied: {repeated_by_column['biopsy_location']}",
            )
            require(
                repeated_by_column["treatment_name"]["status"] == "rejected",
                "learned batch rejection was not applied",
            )
            require(
                all(row.get("reviewed_at") for row in repeated_mappings),
                "not every repeated schema decision was marked as KB-applied",
            )
            repeated_ontology = checked(
                await client.get(f"/api/v1/ontology/mappings/{second_id}", headers=auth)
            ).json()
            repeated_body = [
                row for row in repeated_ontology
                if row["field_name"] == "body_site" and row["raw_value"] in {"lung", "liver"}
            ]
            require(
                {row["raw_value"] for row in repeated_body} == {"lung", "liver"}
                and all(row["status"] == "accepted" and row.get("reviewed_at") for row in repeated_body),
                f"learned ontology decisions were not applied: {repeated_body}",
            )
            repeated_audit = checked(
                await client.get(
                    "/api/v1/audit",
                    headers=auth,
                    params={"study_id": second_id, "action": "harmonize.completed", "limit": 10},
                )
            ).json()
            completion = repeated_audit.get("items", [])
            require(completion, "repeat upload has no harmonize provenance event")
            details = completion[0].get("details") or {}
            require(details.get("schema_cache_hit") is True, f"schema cache miss: {details}")
            require(details.get("ontology_cache_hit") is True, f"ontology cache miss: {details}")
            report.pass_(
                "learned decisions and shared engine proposals apply on repeat upload"
            )

            quality = checked(await client.get(f"/api/v1/quality/{study_id}", headers=auth)).json()
            require(quality["total_columns"] == 4, f"quality total wrong: {quality}")
            current = checked(await client.get(f"/api/v1/mappings/{study_id}", headers=auth)).json()
            truth = {
                row["raw_column"]: (
                    ""
                    if row.get("status") == "rejected"
                    else (row.get("curator_field") or row.get("matched_field") or "")
                )
                for row in current
            }
            evaluation = checked(
                await client.post(
                    f"/api/v1/quality/{study_id}/evaluate",
                    headers=auth,
                    json={"ground_truth": truth},
                )
            ).json()
            require(evaluation["f1"] == 1.0 and evaluation["evaluated_columns"] == 4, f"quality evaluation wrong: {evaluation}")
            report.pass_("quality metrics and accuracy evaluation")

            harmonized_response = checked(
                await client.get(f"/api/v1/export/{study_id}/harmonized", headers=auth)
            )
            harmonized = list(csv.DictReader(io.StringIO(harmonized_response.text)))
            require(len(harmonized) == 3, "harmonized export row count changed")
            # A field mapped to an ontology is written as the lab's four columns.
            curated_site = [
                "original_body_site_value",
                "curated_body_site",
                "curated_body_site_ontology_term_id",
                "curated_body_site_source",
            ]
            require(
                all(name in harmonized[0] for name in curated_site),
                f"harmonized export lacks the curated body_site columns: {list(harmonized[0])}",
            )
            require(
                [row["original_body_site_value"] for row in harmonized] == ["LUNG", "LIVER", "LUNG"]
                and all(
                    row["curated_body_site"] != "NA"
                    and row["curated_body_site_ontology_term_id"] != "NA"
                    and row["curated_body_site_source"] == "biopsy_location"
                    for row in harmonized
                ),
                f"curated body_site columns are wrong: {[{k: row[k] for k in curated_site} for row in harmonized]}",
            )
            require("treatment_name" in harmonized[0], "rejected raw column was dropped from harmonized export")
            rejected_target = rejected_mapping.get("matched_field")
            if rejected_target and rejected_target != "treatment_name":
                require(rejected_target not in harmonized[0], "rejected engine target leaked into harmonized export")

            cbio = checked(await client.get(f"/api/v1/export/{study_id}/cbioportal", headers=auth))
            require(len(cbio.content) > 100, "cBioPortal text export is unexpectedly empty")
            archive = checked(
                await client.get(f"/api/v1/export/{study_id}/cbioportal-study", headers=auth)
            )
            with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
                names = set(bundle.namelist())
                require(any(name.startswith("meta_") for name in names), f"cBioPortal ZIP lacks metadata files: {names}")
                require(any("clinical" in name for name in names), f"cBioPortal ZIP lacks clinical data: {names}")

            labeled = checked(await client.get(f"/api/v1/export/{study_id}/labeled", headers=auth))
            require(len(labeled.text.splitlines()) > 1, "study labeled export has no records")
            require("decision_source" in labeled.text.splitlines()[0], "labeled export missing decision_source column")
            global_labeled = checked(await client.get("/api/v1/export/labeled", headers=auth))
            require(len(global_labeled.text.splitlines()) > 1, "global labeled export has no records")
            curator_global_labeled = await client.get("/api/v1/export/labeled", headers=curator_auth)
            require(curator_global_labeled.status_code == 403, f"non-admin accessed global labeled export: {curator_global_labeled.status_code}")
            sssom = checked(await client.get(f"/api/v1/export/{study_id}/sssom", headers=auth))
            require("#curie_map:" in sssom.text and "semapv:ManualMappingCuration" in sssom.text, "SSSOM TSV export missing required metadata or SEMAPV justification")
            linkml = checked(await client.get(f"/api/v1/export/{study_id}/linkml-check", headers=auth)).json()
            require("ok" in linkml and "violations" in linkml, f"LinkML payload invalid: {linkml}")
            report_payload = checked(
                await client.get(f"/api/v1/export/{study_id}/report", headers=auth)
            ).json()
            require(report_payload.get("study", {}).get("id") == study_id, "mapping report study identity mismatch")
            require(report_payload["summary"]["rejected"] == 1, "report omitted rejected mapping")
            require("treatment_name" not in labeled.text, "rejected mapping leaked into accepted-only labeled export")
            report.pass_("harmonized, cBioPortal, SSSOM, labeled, LinkML, and audit exports")

            samples = checked(await client.get("/api/v1/samples")).json()
            require(isinstance(samples, list) and len(samples) >= 1, f"public sample catalog empty: {samples}")
            if config.get("anonymous_access_enabled", True):
                guest_session = checked(await client.post("/api/v1/auth/anonymous"), 201).json()
                guest_uid = guest_session["user"]["id"]
                extra_user_ids.append(guest_uid)
                guest_auth = {"Authorization": f"Bearer {guest_session['access_token']}"}
                require((await client.get(f"/api/v1/studies/{study_id}", headers=guest_auth)).status_code == 404, "guest saw admin study")
                require((await client.get("/api/v1/admin/users", headers=guest_auth)).status_code == 403, "guest reached admin route")
                require((await client.get("/api/v1/export/labeled", headers=guest_auth)).status_code == 403, "guest reached global labeled export")
                sample_run = checked(
                    await client.post(
                        f"/api/v1/samples/{samples[0]['id']}/harmonize",
                        headers=guest_auth,
                        data={"mode": "schema", "no_egress": "true"},
                    ),
                    202,
                ).json()
                guest_study_id = sample_run["study_id"]
                study_ids.append(guest_study_id)
                g_deadline = time.monotonic() + 300
                g_status = "queued"
                while time.monotonic() < g_deadline:
                    gs = checked(await client.get(f"/api/v1/studies/{guest_study_id}", headers=guest_auth)).json()
                    if gs.get("file_path"):
                        file_keys.add(gs["file_path"])
                    g_status = gs["status"]
                    if g_status in {"review", "failed", "error"}:
                        break
                    await asyncio.sleep(2)
                require(g_status == "review", f"guest sample harmonization ended in {g_status}")
                guest_sssom = checked(await client.get(f"/api/v1/export/{guest_study_id}/sssom", headers=guest_auth))
                require("#curie_map:" in guest_sssom.text, "guest SSSOM export invalid")
                report.pass_("anonymous guest isolation and executable public sample end-to-end")

            audit = checked(
                await client.get(
                    "/api/v1/audit",
                    headers=auth,
                    params={"study_id": study_id, "limit": 100},
                )
            ).json()
            actions = {row["action"] for row in audit["items"]}
            require("harmonize.completed" in actions and "edit" in actions, f"audit trail incomplete: {actions}")
            metrics = checked(await client.get("/metrics", headers=auth))
            require("http" in metrics.text.lower(), "Prometheus metrics payload looks empty")
            report.pass_("append-only audit query and Prometheus metrics")

            await audit_federation(client, auth, admin.id, curator.id, report)

            completed = checked(
                await client.post(f"/api/v1/studies/{study_id}/complete", headers=auth)
            ).json()
            require(completed["status"] == "completed", "study completion did not persist")
            active = checked(await client.get("/api/v1/studies", headers=auth)).json()
            require(all(row["id"] != study_id for row in active), "completed study remains in active list")
            checked(await client.delete(f"/api/v1/studies/{study_id}", headers=auth), 204)
            missing = await client.get(f"/api/v1/studies/{study_id}", headers=auth)
            require(missing.status_code == 404, f"deleted study returned {missing.status_code}")
            report.pass_("study completion, filing, and deletion")

        print(
            f"AUDIT_OK passed={len(report.passed)} skipped={len(report.skipped)}",
            flush=True,
        )
        return report
    finally:
        await cleanup(
            [user.id for user in (admin, curator) if user is not None],
            extra_user_ids,
            study_ids,
            file_keys,
        )
        print(
            "[CLEANUP] studies, jobs, uploads and guest removed; deploy-check accounts disabled",
            flush=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.origin))
    except Exception as exc:
        print(f"AUDIT_FAILED {type(exc).__name__}: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
