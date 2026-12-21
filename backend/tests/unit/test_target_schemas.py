"""Target schemas: the default is the lab's curated cBioPortal vocabulary.

``data/schema/registry/`` is synchronized from ``shbrief/MetaHarmonizerSchemaRegistry``
by ``scripts/sync_schema_registry.py`` (pinned in ``REGISTRY_REF.json``); these
tests verify the committed files stay internally consistent and cannot drift
from the synced schema dictionaries by hand.
"""

from __future__ import annotations

import csv
import json
import re

from app.engine_adapter import _field_corpora, _schema_registry
from scripts import refresh_lab_dictionary as refresh
from scripts import sync_schema_registry as sync_mod

REG = refresh.REGISTRY
PREFIX = refresh.PREFIX


def _dictionary() -> list[dict[str, str]]:
    # The app's reader: the lab writes dictionaries comma- or space-separated (R).
    return _field_corpora._dictionary_rows(str(REG / f"{PREFIX}_schema.csv"))


def _synced_fields() -> int:
    return json.loads(sync_mod.REF_FILE.read_text(encoding="utf-8"))["schemas"]["omicsmlrepo_cbio"]["fields"]


def test_the_lab_vocabulary_is_the_default_and_listed_first(monkeypatch):
    monkeypatch.delenv("ENGINE_TARGET_SCHEMA", raising=False)

    assert _schema_registry.default_key() == "omicsmlprepo_cbio"
    first, *rest = _schema_registry.available_schemas()
    assert first == {
        "key": "omicsmlprepo_cbio",
        "label": "cBioPortal curated (lab vocabulary)",
        "fields": _synced_fields(),
        "has_ontology_dict": True,
    }
    assert [s["key"] for s in rest] == ["cbioportal", "gdc", "cmd"]
    # A schema has an ontology dictionary when the registry ships its data dictionary.
    folders = {prefix: folder for folder, prefix in sync_mod.MANAGED_SCHEMAS}
    for schema in rest:
        dictionary = REG.parent / folders[schema["key"]] / f"{schema['key']}_schema.csv"
        assert schema["has_ontology_dict"] is dictionary.is_file(), schema["key"]


def test_an_operator_default_is_listed_first(monkeypatch):
    monkeypatch.setenv("ENGINE_TARGET_SCHEMA", "gdc")

    assert _schema_registry.default_key() == "gdc"
    assert [s["key"] for s in _schema_registry.available_schemas()] == ["gdc", "omicsmlprepo_cbio", "cbioportal", "cmd"]


def test_the_registry_is_generated_from_the_lab_dictionary():
    rows = _dictionary()
    ref = json.loads(sync_mod.REF_FILE.read_text(encoding="utf-8"))
    assert ref["repo"] == sync_mod.DEFAULT_REPO
    assert len(ref["commit"]) == 40
    assert _synced_fields() == len(rows) > 0
    assert (REG / "meta.yaml").is_file()

    assert (REG / f"{PREFIX}_target_attrs.csv").read_text(encoding="utf-8") == refresh.target_attrs(rows)
    values = json.loads((REG / f"{PREFIX}_target_attrs_allowed_values.json").read_text(encoding="utf-8"))
    fields = {row["col.name"] for row in rows}
    assert set(values) <= fields
    # Every value the dictionary lists is kept (test_sync_schema_registry covers
    # how the engine's preset supplements the rest).
    for field, listed in refresh.allowed_values(rows, {}).items():
        assert set(listed) <= set(values.get(field, [])), field


def test_allowed_values_are_the_lab_lists_and_never_patterns():
    rows = [
        {"col.name": "age_group", "corpus.type": "static_enum", "allowedvalues": "Newborn|Infant|Child"},
        {"col.name": "sex", "corpus.type": "static_enum", "allowedvalues": "Female|Male"},
        {"col.name": "age_at_diagnosis", "corpus.type": "regexp", "allowedvalues": "[0-9]+"},
        {"col.name": "tumor_staging_tnm", "corpus.type": "NA", "allowedvalues": "T[X1-4]N[X0-3]M[X0-1]|pTis|Tis"},
    ]
    values = refresh.allowed_values(rows, {"sex": ["male", "Female"], "cancer_status": ["Tumor Free"]})

    assert values["age_group"] == ["Newborn", "Infant", "Child"]
    assert values["sex"] == ["Female", "Male"]  # the dictionary's spelling wins a repeat
    assert "age_at_diagnosis" not in values and "tumor_staging_tnm" not in values  # patterns
    assert "cancer_status" not in values  # not a field of the dictionary


def test_every_alias_names_a_field_of_the_dictionary():
    fields = {row["col.name"] for row in _dictionary()}
    alias_path = next(REG.glob(f"{PREFIX}_target_attrs_alias*.csv"))
    with open(alias_path, encoding="utf-8") as handle:
        assert {row["field_name"] for row in csv.DictReader(handle)} <= fields


def test_dictionary_lists_use_the_registry_delimiter():
    # The lab's schema registry delimits every list cell with "|"; the engine's
    # corpus builder splits dynamic.enum and dynamic.enum.exclude roots on it,
    # so each piece of an id list is one OBO id.
    obo_id = re.compile(r"^[A-Za-z][A-Za-z0-9]*[:_][^\s;,|]+$")
    for row in _dictionary():
        for column in ("static.enum", "dynamic.enum", "dynamic.enum.exclude"):
            for code in (row.get(column) or "").split("|"):
                assert code.strip() in ("", "NA") or obo_id.match(code.strip()), (row["col.name"], column, code)
        assert ";" not in (row.get("corpus.type") or ""), row["col.name"]
    # A ";" list becomes "|"; a regex keeps its ";" and "|" as the lab wrote it.
    assert refresh.standardize_lists(
        [
            {"allowedvalues": "a;b", "static.enum": "NA"},
            {"allowedvalues": "^[0-9]+(;[0-9]+)*$|NA", "static.enum": "NCIT:C1; NCIT:C2"},
        ]
    ) == [
        {"allowedvalues": "a|b", "static.enum": "NA"},
        {"allowedvalues": "^[0-9]+(;[0-9]+)*$|NA", "static.enum": "NCIT:C1|NCIT:C2"},
    ]


def test_field_separators_follow_the_lab_dictionaries_and_release():
    # A schema's separators are its data dictionary's delimiter column; the
    # lab's release gives one for a field the dictionary leaves without.
    for key, schema in _schema_registry._discover().items():
        expected = dict(_schema_registry._RELEASE_SEPARATORS.get(key, {}))
        if schema["dictionary_path"]:
            for row in _field_corpora._dictionary_rows(schema["dictionary_path"]):
                separator = (row.get("delimiter") or "").strip()
                if separator not in ("", "NA"):
                    expected[row["col.name"].strip().lower()] = separator
        assert _schema_registry.field_separators(key) == expected, key
    assert _schema_registry.field_separators(None) == {}
