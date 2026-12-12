"""Unit tests for the cBioPortal study-folder export (G9 / U21).

Covers the patient/sample clinical split required by the curation checklist
("the clinical file should be split to patient and sample level attribute
files"), the 5-row cBioPortal header, survival-status prefixing, and missing-
value handling. Needs pandas (the exporter imports it), so it skips in the
lightweight test venv.
"""

from __future__ import annotations

import asyncio
import io
import threading
import zipfile

import pytest

pytest.importorskip("pandas")
import pandas as pd  # noqa: E402

from app.services import exporter  # noqa: E402


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_is_patient_level_classification():
    assert exporter._is_patient_level("SEX")
    assert exporter._is_patient_level("OS_STATUS")
    assert exporter._is_patient_level("OS_MONTHS")
    assert exporter._is_patient_level("RFS_STATUS")  # custom survival prefix
    assert exporter._is_patient_level("AGE")
    # Sample-level attributes
    assert not exporter._is_patient_level("SAMPLE_TYPE")
    assert not exporter._is_patient_level("CANCER_TYPE")
    assert not exporter._is_patient_level("ONCOTREE_CODE")


def test_infer_dtype():
    assert exporter._infer_dtype(pd.Series(["1", "2", "3"])) == "NUMBER"
    assert exporter._infer_dtype(pd.Series(["yes", "no", "yes"])) == "BOOLEAN"
    assert exporter._infer_dtype(pd.Series(["lung", "liver"])) == "STRING"
    # pandas reads TRUE/FALSE as booleans (object dtype when a cell is blank).
    assert exporter._infer_dtype(pd.Series([True, False])) == "BOOLEAN"
    assert exporter._infer_dtype(pd.Series([True, None, False], dtype=object)) == "BOOLEAN"
    assert exporter._infer_dtype(pd.Series([1, 0, 1])) == "NUMBER"


def test_clinical_column_specs_excludes_ids_and_banned_and_dedupes():
    raw_df = pd.DataFrame(
        {
            "subject": ["p1", "p2"],
            "samp": ["s1", "s2"],
            "gender": ["male", "female"],
            "tissue": ["lung", "liver"],
            "tissue2": ["lung", "liver"],
            "mut": ["1", "2"],
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
        {"raw_column": "tissue", "matched_field": "BODY_SITE", "status": "accepted"},
        # Merged into the one BODY_SITE attribute, in upload order.
        {"raw_column": "tissue2", "matched_field": "BODY_SITE", "status": "accepted"},
        # Banned auto-populated attribute.
        {"raw_column": "mut", "matched_field": "MUTATION_COUNT", "status": "accepted"},
        # Rejected mapping — ignored.
        {"raw_column": "tissue", "matched_field": "WHATEVER", "status": "rejected"},
    ]
    specs = exporter._clinical_column_specs(mappings, raw_df)
    targets = [s["target"] for s in specs]
    assert "PATIENT_ID" not in targets
    assert "SAMPLE_ID" not in targets
    assert "MUTATION_COUNT" not in targets
    assert targets.count("BODY_SITE") == 1
    assert next(s for s in specs if s["target"] == "BODY_SITE")["sources"] == ["tissue", "tissue2"]
    assert "SEX" in targets


def test_merged_attributes_join_values_and_fall_back_to_string():
    raw_df, raw_text = _frames(
        "patient,sample,stage,stage2,count,count2,ffpe,ffpe_code\n"
        "P1,S1,II,IIb,3,3,yes,1\n"
        "P2,S2,,III,,7,no,0\n"
        "P3,S3,IV,,5,8,,1\n"
    )
    mappings = [
        {"raw_column": "patient", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "sample", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "stage", "matched_field": "tumor_stage", "status": "accepted"},
        {"raw_column": "stage2", "matched_field": "tumor_stage", "status": "accepted"},
        {"raw_column": "count", "matched_field": "visits", "status": "accepted"},
        {"raw_column": "count2", "matched_field": "visits", "status": "accepted"},
        {"raw_column": "ffpe", "matched_field": "ffpe", "status": "accepted"},
        {"raw_column": "ffpe_code", "matched_field": "ffpe", "status": "accepted"},
    ]
    specs = exporter._clinical_column_specs(mappings, raw_df)
    assert [(s["target"], s["sources"], s["dtype"]) for s in specs] == [
        ("TUMOR_STAGE", ["stage", "stage2"], "STRING"),
        ("VISITS", ["count", "count2"], "NUMBER"),
        # yes/no merged with numbers is text: "1" must not become TRUE.
        ("FFPE", ["ffpe", "ffpe_code"], "STRING"),
    ]
    cols = [
        exporter._id_spec("PATIENT_ID", "patient", "Patient Identifier", "Unique patient identifier"),
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        *specs,
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df, {}, raw_text).rstrip("\n").split("\n")

    # Two numbers in one cell are no longer a NUMBER, so the attribute is declared STRING.
    assert lines[2].split("\t") == ["#STRING", "STRING", "STRING", "STRING", "STRING"]
    assert [line.split("\t") for line in lines[5:]] == [
        ["P1", "S1", "II<;>IIb", "3", "yes<;>1"],
        ["P2", "S2", "III", "7", "no<;>0"],
        ["P3", "S3", "IV", "5<;>8", "1"],
    ]


def test_merged_attributes_use_the_field_separator_of_the_lab_dictionary():
    raw_df, raw_text = _frames(
        "patient,sample,design,design2,site,site2\n"
        "P1,S1,cohort,longitudinal,lung,liver\n"
    )
    mappings = [
        {"raw_column": "patient", "matched_field": "patientId", "status": "accepted"},
        {"raw_column": "sample", "matched_field": "sampleId", "status": "accepted"},
        {"raw_column": "design", "matched_field": "study_design", "status": "accepted"},
        {"raw_column": "design2", "matched_field": "study_design", "status": "accepted"},
        {"raw_column": "site", "matched_field": "body_site", "status": "accepted"},
        {"raw_column": "site2", "matched_field": "body_site", "status": "accepted"},
    ]
    specs = exporter._clinical_column_specs(mappings, raw_df, {"study_design": ";", "body_site": "<;>"})
    assert [(s["target"], s["separator"]) for s in specs] == [("STUDY_DESIGN", ";"), ("BODY_SITE", "<;>")]
    cols = [
        exporter._id_spec("PATIENT_ID", "patient", "Patient Identifier", "Unique patient identifier"),
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        *specs,
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df, {}, raw_text).rstrip("\n").split("\n")

    assert lines[5].split("\t") == ["P1", "S1", "cohort;longitudinal", "lung<;>liver"]


def test_write_clinical_tsv_header_and_values():
    cols = [
        exporter._id_spec("PATIENT_ID", "subject", "Patient Identifier", "Unique patient identifier"),
        exporter._id_spec("SAMPLE_ID", "samp", "Sample Identifier", "Unique sample identifier"),
        {"raw": "os_s", "target": "OS_STATUS", "display": "Os Status", "description": "Os status", "dtype": "STRING", "priority": 10},
        {"raw": "os_m", "target": "OS_MONTHS", "display": "Os Months", "description": "Os months", "dtype": "NUMBER", "priority": 10},
    ]
    raw_df = pd.DataFrame(
        {
            "subject": ["p 1", "p2"],  # space -> sanitized to underscore
            "samp": ["s1", "s2"],
            "os_s": ["LIVING", "DECEASED"],
            "os_m": ["10.5", None],
        }
    )
    tsv = exporter._write_clinical_tsv(cols, raw_df)
    lines = tsv.rstrip("\n").split("\n")
    # 5 header rows + 2 data rows
    assert len(lines) == 7
    assert lines[0].startswith("#")  # display names
    assert lines[4].split("\t") == ["PATIENT_ID", "SAMPLE_ID", "OS_STATUS", "OS_MONTHS"]
    row1 = lines[5].split("\t")
    assert row1[0] == "p_1"  # sanitized ID
    assert row1[2] == "0:LIVING"  # survival prefixed (OS_MONTHS exists)
    row2 = lines[6].split("\t")
    assert row2[2] == "1:DECEASED"
    assert row2[3] == ""  # NaN -> empty, not "nan"


def _boolean_spec(raw: str, target: str) -> dict:
    return {"raw": raw, "target": target, "display": target.title(),
            "description": target.lower(), "dtype": "BOOLEAN", "priority": 1}


def test_boolean_attributes_are_written_as_true_or_false():
    # cBioPortal's validateData.py accepts only TRUE / FALSE in a BOOLEAN column.
    raw_df = pd.DataFrame({"samp": list("abcde"), "ffpe": ["Yes", "no", None, "TRUE", "false"]})
    cols = [
        exporter._id_spec("SAMPLE_ID", "samp", "Sample Identifier", "Unique sample identifier"),
        _boolean_spec("ffpe", "FFPE"),
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df).splitlines()

    assert lines[2] == "#STRING\tBOOLEAN"
    assert [line.split("\t")[1] for line in lines[5:]] == ["TRUE", "FALSE", "", "TRUE", "FALSE"]


def test_a_boolean_column_rewritten_to_other_terms_is_declared_string():
    raw_df = pd.DataFrame({"samp": ["a", "b"], "pregnant": ["yes", "no"]})
    cols = [
        exporter._id_spec("SAMPLE_ID", "samp", "Sample Identifier", "Unique sample identifier"),
        _boolean_spec("pregnant", "PREGNANT"),
    ]
    rewrites = {"PREGNANT": {"yes": "Pregnant", "no": "Not pregnant"}}

    lines = exporter._write_clinical_tsv(cols, raw_df, rewrites).splitlines()

    assert lines[2] == "#STRING\tSTRING"
    assert [line.split("\t")[1] for line in lines[5:]] == ["Pregnant", "Not pregnant"]


def test_banned_checklist_columns_stripped():
    raw_df = pd.DataFrame(
        {
            "subject": ["p1"],
            "religion": ["x"],
            "msi": ["y"],
            "gender": ["male"],
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        # Checklist-banned by target id.
        {"raw_column": "religion", "matched_field": "Religion", "status": "accepted"},
        {"raw_column": "msi", "matched_field": "MSI comments", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    targets = [s["target"] for s in exporter._clinical_column_specs(mappings, raw_df)]
    assert "RELIGION" not in targets
    assert "MSI_COMMENTS" not in targets
    assert "SEX" in targets


def test_banned_by_raw_column_name():
    # Banned even if the mapper picked a non-banned target, matched on raw name.
    raw_df = pd.DataFrame({"Part-A consent": ["yes"], "gender": ["male"]})
    mappings = [
        {"raw_column": "Part-A consent", "matched_field": "CONSENT", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    targets = [s["target"] for s in exporter._clinical_column_specs(mappings, raw_df)]
    assert "CONSENT" not in targets
    assert "SEX" in targets


def test_smart_quotes_stripped_and_lf_endings():
    cols = [
        exporter._id_spec("PATIENT_ID", "subject", "Patient Identifier", "Unique patient identifier"),
        exporter._id_spec("SAMPLE_ID", "samp", "Sample Identifier", "Unique sample identifier"),
        {"raw": "note", "target": "NOTE", "display": "Note", "description": "Note", "dtype": "STRING", "priority": 1},
    ]
    raw_df = pd.DataFrame(
        {
            "subject": ["p1"],
            "samp": ["s1"],
            "note": ["he said \u201chello\u201d and \u2018bye\u2019"],
        }
    )
    tsv = exporter._write_clinical_tsv(cols, raw_df)
    # LF only — no CR.
    assert "\r" not in tsv
    data_row = tsv.rstrip("\n").split("\n")[5]
    assert "\u201c" not in data_row and "\u201d" not in data_row
    assert '"hello"' in data_row
    assert "'bye'" in data_row


# ---------------------------------------------------------------------------
# Full study-folder export (patient/sample split)
# ---------------------------------------------------------------------------


def _patch_repos(monkeypatch, mappings, study, ontology=None):
    async def _get_mappings(db, study_id):
        return mappings

    async def _get_study(db, study_id):
        return study

    async def _get_ontology(db, study_id):
        return ontology or []

    monkeypatch.setattr(exporter.mappings_repo, "get_mappings", _get_mappings)
    monkeypatch.setattr(exporter.studies_repo, "get_study", _get_study)
    monkeypatch.setattr(exporter.ontology_repo, "get_ontology_mappings", _get_ontology)


def test_study_folder_splits_patient_and_sample(monkeypatch):
    # Two samples for patient p1, one for p2 -> 2 unique patients.
    raw_df = pd.DataFrame(
        {
            "subject": ["p1", "p1", "p2"],
            "samp": ["s1", "s2", "s3"],
            "gender": ["male", "male", "female"],
            "tissue": ["lung", "lung", "liver"],
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
        {"raw_column": "tissue", "matched_field": "SAMPLE_TYPE", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "My Study"})

    zip_bytes = asyncio.run(exporter.export_cbioportal_study(None, "study1", raw_df))
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    names = set(zf.namelist())
    assert {
        "meta_study.txt",
        "meta_clinical_patient.txt",
        "data_clinical_patient.txt",
        "meta_clinical_sample.txt",
        "data_clinical_sample.txt",
    } <= names

    patient = zf.read("data_clinical_patient.txt").decode().rstrip("\n").split("\n")
    sample = zf.read("data_clinical_sample.txt").decode().rstrip("\n").split("\n")

    # Patient file: PATIENT_ID + SEX (patient-level); one row per unique patient.
    assert patient[4].split("\t") == ["PATIENT_ID", "SEX"]
    assert len(patient) == 5 + 2  # 2 unique patients

    # Sample file: PATIENT_ID + SAMPLE_ID + SAMPLE_TYPE; one row per sample.
    assert sample[4].split("\t") == ["PATIENT_ID", "SAMPLE_ID", "SAMPLE_TYPE"]
    assert len(sample) == 5 + 3  # 3 samples

    # SEX is patient-level only, not duplicated into the sample file.
    assert "SEX" not in sample[4].split("\t")


def test_study_folder_meta_files_reference_data(monkeypatch):
    raw_df = pd.DataFrame({"subject": ["p1"], "samp": ["s1"], "gender": ["male"]})
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "Study X"})

    zip_bytes = asyncio.run(exporter.export_cbioportal_study(None, "study1", raw_df))
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))

    meta_patient = zf.read("meta_clinical_patient.txt").decode()
    assert "datatype: PATIENT_ATTRIBUTES" in meta_patient
    assert "data_filename: data_clinical_patient.txt" in meta_patient

    meta_sample = zf.read("meta_clinical_sample.txt").decode()
    assert "datatype: SAMPLE_ATTRIBUTES" in meta_sample
    assert "data_filename: data_clinical_sample.txt" in meta_sample

    meta_study = zf.read("meta_study.txt").decode()
    assert "cancer_study_identifier:" in meta_study


def test_study_folder_includes_case_list_and_license(monkeypatch):
    raw_df = pd.DataFrame(
        {
            "subject": ["p1", "p1", "p2"],
            "samp": ["s1", "s2", "s3"],
            "gender": ["male", "male", "female"],
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "Study Y"})

    zip_bytes = asyncio.run(exporter.export_cbioportal_study(None, "study1", raw_df))
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    names = set(zf.namelist())
    assert "case_lists/cases_all.txt" in names
    assert "LICENSE" in names

    case_list = zf.read("case_lists/cases_all.txt").decode()
    assert "stable_id: study_y_all" in case_list
    assert "case_list_ids: s1\ts2\ts3" in case_list
    # No add_global_case_list (would collide with the explicit list).
    assert "add_global_case_list" not in zf.read("meta_study.txt").decode()


def test_study_folder_applies_value_rewrites(monkeypatch):
    raw_df = pd.DataFrame(
        {
            "subject": ["p1", "p2"],
            "samp": ["s1", "s2"],
            "gender": ["male", "female"],
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    # Curator confirmed male->Male, female->Female for the SEX field.
    ontology = [
        {"field_name": "SEX", "raw_value": "male", "ontology_term": "Male",
         "ontology_id": None, "status": "accepted", "curator_term": None, "confidence_score": 1.0},
        {"field_name": "SEX", "raw_value": "female", "ontology_term": "Female",
         "ontology_id": None, "status": "accepted", "curator_term": None, "confidence_score": 1.0},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "Study Z"}, ontology)

    zip_bytes = asyncio.run(exporter.export_cbioportal_study(None, "study1", raw_df))
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    patient = zf.read("data_clinical_patient.txt").decode().rstrip("\n").split("\n")
    # SEX is patient-level; rows 5 (header ids) then data — values rewritten.
    assert patient[4].split("\t") == ["PATIENT_ID", "SEX"]
    sexes = {patient[5].split("\t")[1], patient[6].split("\t")[1]}
    assert sexes == {"Male", "Female"}


# ---------------------------------------------------------------------------
# Labeled dataset export (G9 data loop)
# ---------------------------------------------------------------------------


def test_labeled_dataset_csv_has_accepted_rows(monkeypatch):
    raw_df = pd.DataFrame({"gender": ["male", "female"], "tissue": ["lung", "liver"]})
    mappings = [
        {"raw_column": "gender", "matched_field": "SEX", "curator_field": None,
         "status": "accepted", "confidence_score": 0.99, "stage": "stage1", "method": "std_exact"},
        # Rejected — must NOT appear in the labeled set.
        {"raw_column": "tissue", "matched_field": "BODY_SITE", "curator_field": None,
         "status": "rejected", "confidence_score": 0.4, "stage": "stage3", "method": "semantic"},
    ]
    ontology = [
        {"field_name": "BODY_SITE", "raw_value": "stool", "ontology_term": "feces",
         "ontology_id": "UBERON:0001988", "status": "accepted", "curator_term": None,
         "confidence_score": 1.0},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "S", "schema_version_id": 2}, ontology)

    csv_text = asyncio.run(exporter.export_labeled_dataset(None, "study1", raw_df, "csv"))
    lines = csv_text.rstrip("\n").split("\n")
    header = lines[0].split(",")
    assert header == exporter.LABELED_FIELDNAMES
    # 1 accepted schema mapping + 1 accepted ontology mapping = 2 data rows.
    assert len(lines) == 1 + 2
    body = csv_text
    assert "schema_mapping,gender" in body
    assert "SEX" in body
    assert "ontology_mapping,BODY_SITE" in body
    assert "UBERON:0001988" in body
    assert "feces" in body
    # schema_version stamped.
    assert ",2," in body
    # rejected mapping excluded.
    assert "rejected" not in body


def test_labeled_dataset_jsonl(monkeypatch):
    import json

    raw_df = pd.DataFrame({"gender": ["male", "female"]})
    mappings = [
        {"raw_column": "gender", "matched_field": "SEX", "curator_field": None,
         "status": "accepted", "confidence_score": 0.99, "stage": "stage1", "method": "std_exact"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "S", "schema_version_id": 1})

    jsonl = asyncio.run(exporter.export_labeled_dataset(None, "study1", raw_df, "jsonl"))
    records = [json.loads(ln) for ln in jsonl.rstrip("\n").split("\n")]
    assert len(records) == 1
    assert records[0]["record_type"] == "schema_mapping"
    assert records[0]["accepted_target"] == "SEX"
    assert records[0]["raw_sample_values"] == "male;female"


# ---------------------------------------------------------------------------
# LinkML gate via the exporter (parses the generated TSV)
# ---------------------------------------------------------------------------


def test_linkml_check_passes_on_clean_export(monkeypatch):
    raw_df = pd.DataFrame(
        {
            "subject": ["p1", "p2"],
            "samp": ["s1", "s2"],
            "gender": ["male", "female"],
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    # Curator resolved the SEX values to the controlled vocabulary.
    ontology = [
        {"field_name": "SEX", "raw_value": "male", "ontology_term": "Male",
         "ontology_id": None, "status": "accepted", "curator_term": None, "confidence_score": 1.0},
        {"field_name": "SEX", "raw_value": "female", "ontology_term": "Female",
         "ontology_id": None, "status": "accepted", "curator_term": None, "confidence_score": 1.0},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "S"}, ontology)

    result = asyncio.run(exporter.linkml_check(None, "study1", raw_df))
    assert result["ok"] is True
    assert result["violations"] == []


def test_linkml_check_flags_unresolved_values(monkeypatch):
    raw_df = pd.DataFrame(
        {
            "subject": ["p1", "p2"],
            "samp": ["s1", "s2"],
            "gender": ["male", "female"],  # not resolved to Male/Female
        }
    )
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "S"})

    result = asyncio.run(exporter.linkml_check(None, "study1", raw_df))
    assert result["ok"] is False
    bad = {v["value"] for v in result["violations"]}
    assert bad == {"male", "female"}


def test_exports_build_their_files_off_the_event_loop(monkeypatch):
    """The cell-by-cell work runs in worker threads: one large export must not
    stall every other request waiting on the API's event loop."""
    raw_df = pd.DataFrame({"subject": ["p1"], "samp": ["s1"], "gender": ["male"]})
    mappings = [
        {"raw_column": "subject", "matched_field": "PATIENT_ID", "status": "accepted"},
        {"raw_column": "samp", "matched_field": "SAMPLE_ID", "status": "accepted"},
        {"raw_column": "gender", "matched_field": "SEX", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "Threads"})
    calls: list[tuple[str, bool]] = []

    def spy(owner, name: str) -> None:
        real = getattr(owner, name)

        def wrapper(*args, **kwargs):
            calls.append((name, threading.current_thread() is threading.main_thread()))
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    for name in (
        "harmonize_table",
        "_write_clinical_tsv",
        "_distinct_sample_values",
        "_parse_clinical_columns",
    ):
        spy(exporter, name)
    spy(exporter.HarmonizedTable, "to_csv")

    asyncio.run(exporter.export_harmonized_csv(None, "study1", raw_df))
    asyncio.run(exporter.export_cbioportal(None, "study1", raw_df))
    asyncio.run(exporter.export_cbioportal_study(None, "study1", raw_df))
    asyncio.run(exporter.export_labeled_dataset(None, "study1", raw_df, "csv"))
    asyncio.run(exporter.linkml_check(None, "study1", raw_df))

    assert {name for name, _ in calls} == {
        "harmonize_table",
        "to_csv",
        "_write_clinical_tsv",
        "_distinct_sample_values",
        "_parse_clinical_columns",
    }
    assert [name for name, on_loop in calls if on_loop] == []



# ---------------------------------------------------------------------------
# Cells as uploaded (the same text as the Harmonized CSV)
# ---------------------------------------------------------------------------


def _frames(upload: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The upload as the export endpoints read it: type-inferred, and as text."""
    return (
        pd.read_csv(io.StringIO(upload), low_memory=False),
        pd.read_csv(io.StringIO(upload), dtype=str, keep_default_na=False),
    )


def _spec(raw: str, target: str, dtype: str = "STRING") -> dict:
    return {"raw": raw, "target": target, "display": target.title(),
            "description": target.lower(), "dtype": dtype, "priority": 1}


def test_cells_keep_their_uploaded_text():
    raw_df, raw_text = _frames("patient,sample,age,bmi\nP1,0012,045,22.50\nP2,0013,NA,19\n")
    cols = [
        exporter._id_spec("PATIENT_ID", "patient", "Patient Identifier", "Unique patient identifier"),
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        _spec("age", "AGE", exporter._infer_dtype(raw_df["age"])),
        _spec("bmi", "BMI", exporter._infer_dtype(raw_df["bmi"])),
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df, raw_text=raw_text).splitlines()

    assert lines[2] == "#STRING\tSTRING\tNUMBER\tNUMBER"
    assert [line.split("\t") for line in lines[5:]] == [
        ["P1", "0012", "045", "22.50"],
        ["P2", "0013", "", "19"],
    ]


def test_true_false_columns_are_boolean():
    raw_df, raw_text = _frames("sample,smoker\na,TRUE\nb,false\nc,\n")
    cols = [
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        _spec("smoker", "SMOKER", exporter._infer_dtype(raw_df["smoker"])),
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df, raw_text=raw_text).splitlines()

    assert lines[2] == "#STRING\tBOOLEAN"
    assert [line.split("\t")[1] for line in lines[5:]] == ["TRUE", "FALSE", ""]


def test_cells_stay_on_one_line_and_are_never_quoted():
    # cBioPortal reads line by line and keeps quotation marks as part of a value.
    raw_df, raw_text = _frames(
        'sample,note\na,"line1\nline2"\nb,"say ""hi"""\nc,\u201csmart\u201d\nd,"tab\there"\n'
    )
    cols = [
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        _spec("note", "NOTE"),
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df, raw_text=raw_text).splitlines()

    assert lines[5:] == ["a\tline1 line2", 'b\tsay "hi"', 'c\t"smart"', "d\ttab here"]


def test_a_value_mapped_after_a_schema_edit_is_rewritten():
    # The pipeline keys an ontology row by the inferred value ("1.0"); a re-map
    # after a schema edit by the uploaded text ("1"). Both must rewrite the cell,
    # and a curator's term wins over the engine's for the same value.
    raw_df, raw_text = _frames("sample,sex_code\na,1\nb,2\nc,\n")
    rewrites = exporter.FieldRewrites()
    rewrites.update({"1": "Male", "2.0": "engine term", "2": "Female"})
    rewrites.reviewed.add("2")
    cols = [
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        _spec("sex_code", "SEX"),
    ]

    lines = exporter._write_clinical_tsv(cols, raw_df, {"SEX": rewrites}, raw_text).splitlines()

    assert [line.split("\t")[1] for line in lines[5:]] == ["Male", "Female", ""]


def test_a_number_column_rewritten_to_terms_is_declared_string():
    # A coded column (1/2) is NUMBER until its values carry terms; validateData.py
    # rejects text in a NUMBER attribute.
    raw_df, raw_text = _frames("sample,sex_code,age\na,1,45\nb,2,52\nc,,\n")
    cols = [
        exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"),
        _spec("sex_code", "SEX", exporter._infer_dtype(raw_df["sex_code"])),
        _spec("age", "AGE", exporter._infer_dtype(raw_df["age"])),
    ]

    lines = exporter._write_clinical_tsv(
        cols, raw_df, {"SEX": {"1.0": "Male", "2.0": "Female"}}, raw_text
    ).splitlines()

    assert lines[2] == "#STRING\tSTRING\tNUMBER"
    assert [line.split("\t")[1:] for line in lines[5:]] == [["Male", "45"], ["Female", "52"], ["", ""]]


def test_predefined_string_attributes_are_declared_string():
    # cBioPortal fixes the type of its predefined attributes: SEX and
    # OTHER_SAMPLE_ID are STRING even when the column holds 1/2 or yes/no.
    raw_df, raw_text = _frames("sample,sex_code,alt_id,smoker\na,1,yes,TRUE\nb,2,no,FALSE\n")
    mappings = [
        {"raw_column": "sex_code", "matched_field": "sex", "status": "accepted"},
        {"raw_column": "alt_id", "matched_field": "other_sample_id", "status": "accepted"},
        {"raw_column": "smoker", "matched_field": "smoker", "status": "accepted"},
    ]

    specs = exporter._clinical_column_specs(mappings, raw_df)
    cols = [exporter._id_spec("SAMPLE_ID", "sample", "Sample Identifier", "Unique sample identifier"), *specs]
    lines = exporter._write_clinical_tsv(cols, raw_df, raw_text=raw_text).splitlines()

    assert lines[4] == "SAMPLE_ID\tSEX\tOTHER_SAMPLE_ID\tSMOKER"
    assert lines[2] == "#STRING\tSTRING\tSTRING\tBOOLEAN"
    assert [line.split("\t")[1:] for line in lines[5:]] == [["1", "yes", "TRUE"], ["2", "no", "FALSE"]]


def test_study_folder_uses_the_uploaded_ids_in_every_file(monkeypatch):
    raw_df, raw_text = _frames(
        "patient,sample,sex\n007,0012,F\n7,0013,M\n007,0014,F\n"
    )
    mappings = [
        {"raw_column": "patient", "matched_field": "patient_id", "status": "accepted"},
        {"raw_column": "sample", "matched_field": "sample_id", "status": "accepted"},
        {"raw_column": "sex", "matched_field": "sex", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "Ids"})

    zf = zipfile.ZipFile(io.BytesIO(asyncio.run(
        exporter.export_cbioportal_study(None, "ids", raw_df, raw_text=raw_text)
    )))

    def body(name: str) -> list[list[str]]:
        return [line.split("\t") for line in zf.read(name).decode().splitlines()[5:]]

    # "007" and "7" are different patients, though both read as the number 7.
    assert body("data_clinical_patient.txt") == [["007", "F"], ["7", "M"]]
    assert body("data_clinical_sample.txt") == [["007", "0012"], ["7", "0013"], ["007", "0014"]]
    assert "case_list_ids: 0012\t0013\t0014" in zf.read("case_lists/cases_all.txt").decode()


def test_the_lab_vocabulary_identifiers_are_the_cbioportal_ids(monkeypatch):
    # The default target schema, the lab's curated vocabulary, names the
    # identifiers patientId and sampleId.
    assert [exporter._cbio_id(f) for f in ("patientId", "sampleId", "body_site", "OS_STATUS")] == [
        "PATIENT_ID", "SAMPLE_ID", "BODY_SITE", "OS_STATUS",
    ]
    raw_df, raw_text = _frames("pid,sid,sex\nP1,S1,F\nP2,S2,M\n")
    mappings = [
        {"raw_column": "pid", "matched_field": "patientId", "status": "accepted"},
        {"raw_column": "sid", "matched_field": "sampleId", "status": "accepted"},
        {"raw_column": "sex", "matched_field": "sex", "status": "accepted"},
    ]
    _patch_repos(monkeypatch, mappings, {"name": "Lab"})

    zf = zipfile.ZipFile(io.BytesIO(asyncio.run(
        exporter.export_cbioportal_study(None, "lab", raw_df, raw_text=raw_text)
    )))

    patient = zf.read("data_clinical_patient.txt").decode().splitlines()
    sample = zf.read("data_clinical_sample.txt").decode().splitlines()
    assert patient[4].split("\t") == ["PATIENT_ID", "SEX"]
    assert sample[4].split("\t") == ["PATIENT_ID", "SAMPLE_ID"]
    assert [line.split("\t") for line in sample[5:]] == [["P1", "S1"], ["P2", "S2"]]
