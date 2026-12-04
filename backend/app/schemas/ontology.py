"""API schemas for value → ontology-term mappings and term search."""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, field_validator

_VALID_ONTOLOGY_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}[:_][A-Za-z0-9._-]+$")


class OntologyMappingOut(BaseModel):
    id: int
    study_id: str
    field_name: str
    raw_value: str
    ontology_term: Optional[str] = None
    ontology_id: Optional[str] = None
    confidence_score: Optional[float] = None
    status: str = "pending"
    decision_source: Optional[str] = None
    curator_term: Optional[str] = None
    curator_id: Optional[str] = None
    reviewed_at: Optional[str] = None
    reviewed_by: Optional[str] = None


class OntologyEditRequest(BaseModel):
    new_term: str
    new_id: Optional[str] = None
    note: str = ""
    remember: bool = True  # ADR-0002: remember for the curator's future studies

    @field_validator("new_id")
    @classmethod
    def _validate_new_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _VALID_ONTOLOGY_ID_RE.fullmatch(cleaned):
            raise ValueError(
                "Ontology ID must be a valid CURIE such as 'NCIT:C20197' or 'UBERON:0001988'."
            )
        return cleaned


class OntologySearchResult(BaseModel):
    term: str
    ontology_id: str
    ontology: str
    score: float
