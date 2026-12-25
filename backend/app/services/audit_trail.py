"""What the audit log records about curation decisions and job ends.

``schema_change`` and ``ontology_change`` give the mapping a decision acted on
(``target``) and what the review page showed for it ``before`` and ``after``,
so an audit row still says what happened once its study is deleted.
``record_job_end`` writes a job's final failure or cancellation.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import JobRun
from app.repositories import audit as audit_repo
from app.repositories import studies as studies_repo
from app.services.exporter import resolved_ontology_term_and_id


def schema_target(row: Mapping[str, Any]) -> dict[str, Any]:
    """The column mapping a row of the mappings repository describes."""
    return {"type": "schema_mapping", "id": row["id"], "label": row.get("raw_column")}


def schema_change(
    before: Mapping[str, Any], after: Mapping[str, Any] | None
) -> dict[str, Any]:
    """``before`` and ``after`` are rows of the mappings repository."""
    return {
        "target": schema_target(before),
        "before": _schema_state(before),
        "after": _schema_state(after) if after else None,
    }


def ontology_change(
    before: Mapping[str, Any], after: Mapping[str, Any] | None
) -> dict[str, Any]:
    """``before`` and ``after`` are rows of the ontology repository."""
    return {
        "target": {
            "type": "ontology_mapping",
            "id": before["id"],
            "label": f"{before.get('field_name')}: {before.get('raw_value')}",
        },
        "before": _ontology_state(before),
        "after": _ontology_state(after) if after else None,
    }


def _schema_state(row: Mapping[str, Any]) -> dict[str, Any]:
    # The field the review page shows: the curator's edit, else the suggestion.
    return {
        "raw_column": row.get("raw_column"),
        "field": row.get("curator_field") or row.get("matched_field"),
        "status": row.get("status"),
    }


def _ontology_state(row: Mapping[str, Any]) -> dict[str, Any]:
    # The term and CURIE the exports use for this value.
    term, curie = resolved_ontology_term_and_id(row)
    return {
        "field": row.get("field_name"),
        "raw_value": row.get("raw_value"),
        "term": term,
        "curie": curie or None,
        "status": row.get("status"),
    }


async def record_job_end(db: AsyncSession, job: JobRun) -> None:
    """Audit a job's final failure or cancellation for its study's owner. A
    guest's job (the audit log skips guests) or a gone study writes nothing."""
    study = await studies_repo.get_study(db, job.study_id) if job.study_id else None
    if study is None:
        return
    details = {"job_id": job.id, "attempt": job.attempt}
    if job.state == "failed":
        # Only the code: the raw error can hold internal paths and hosts, and
        # the study's owner can read this row in the JSON report.
        details["error_code"] = job.error_code
    await audit_repo.add_audit_entry(
        db,
        study_id=job.study_id,
        action=f"job.{job.state}",
        new_value=details.get("error_code"),
        actor_id=study.get("owner_id"),
        actor_kind="system",
        details=details,
    )
