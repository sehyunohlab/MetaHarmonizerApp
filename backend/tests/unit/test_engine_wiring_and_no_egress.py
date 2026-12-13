"""Unit tests for custom-alias merging, uploaded SchemaVersion wiring,
strict no-egress / offline NCI EVS mode, and upstream engine compatibility."""

from __future__ import annotations

import json
import types
from pathlib import Path

import pandas as pd

from app.engine_adapter import _perf
from app.engine_adapter.metaharmonizer_impl import MetaHarmonizerAdapter


def test_registry_schema_merges_admin_aliases_without_mutating_registry(
    tmp_path, monkeypatch
):
    """Admin custom aliases must merge on top of a registry schema's built-in
    aliases into a separate merged file and reach SchemaMapEngine."""
    backend_data = tmp_path / "data"
    reg_dir = backend_data / "schema" / "registry" / "demo"
    alias_dir = backend_data / "schema" / "aliases"
    reg_dir.mkdir(parents=True)
    alias_dir.mkdir(parents=True)

    target_csv = reg_dir / "demo_target_attrs.csv"
    target_csv.write_text("field_name,is_numeric_field\nsex,no\nage,yes\n", encoding="utf-8")
    builtin_alias = reg_dir / "demo_target_attrs_alias.csv"
    builtin_bytes = b"source,field_name\ngender,sex\n"
    builtin_alias.write_bytes(builtin_bytes)
    admin_alias = alias_dir / "current.alias.csv"
    admin_alias.write_text("source,field_name\npatient_sex_custom,sex\n", encoding="utf-8")

    # Point adapter's backend dir resolution at tmp_path via a fake __file__.
    import app.engine_adapter.metaharmonizer_impl as impl_mod
    from app.engine_adapter import _schema_registry

    fake_file = tmp_path / "app" / "engine_adapter" / "metaharmonizer_impl.py"
    monkeypatch.setattr(impl_mod, "__file__", str(fake_file))
    monkeypatch.setattr(
        _schema_registry,
        "resolve",
        lambda key: {
            "key": "demo",
            "target_schema_path": str(target_csv),
            "alias_dict_path": str(builtin_alias),
            "value_dict_path": None,
        }
        if key == "demo"
        else None,
    )

    captured: list[tuple[tuple, dict]] = []

    class FakeEngine:
        def __init__(self, *args, **kwargs):
            captured.append((args, kwargs))

    fake_pkg = types.SimpleNamespace(SchemaMapEngine=FakeEngine)
    monkeypatch.setattr(impl_mod, "_require_pkg", lambda: fake_pkg)
    monkeypatch.setattr(_perf, "install_patches", lambda: None)

    adapter = MetaHarmonizerAdapter(mode="manual")
    adapter._engine_for("study.csv", "demo")

    assert len(captured) == 1
    kwargs = captured[0][1]
    assert kwargs["target_schema_path"] == str(target_csv)
    merged_path = Path(kwargs["alias_dict_path"])
    assert merged_path != builtin_alias
    assert merged_path.exists()
    merged_df = pd.read_csv(merged_path)
    pairs = set(zip(merged_df["source"], merged_df["field_name"]))
    assert ("gender", "sex") in pairs
    assert ("patient_sex_custom", "sex") in pairs
    # Tracked registry alias file must never be mutated.
    assert builtin_alias.read_bytes() == builtin_bytes


def test_uploaded_wide_schema_version_compiles_and_reaches_engine(tmp_path, monkeypatch):
    """An admin-uploaded wide curated-fields CSV must compile into
    target_attrs.csv + allowed_values.json and override the registry schema."""
    import app.engine_adapter.metaharmonizer_impl as impl_mod
    from app.engine_adapter import _schema_registry

    fake_file = tmp_path / "app" / "engine_adapter" / "metaharmonizer_impl.py"
    monkeypatch.setattr(impl_mod, "__file__", str(fake_file))
    monkeypatch.setattr(_schema_registry, "resolve", lambda _k: None)
    monkeypatch.setattr(_perf, "install_patches", lambda: None)

    uploaded = tmp_path / "custom_v2.csv"
    pd.DataFrame(
        {
            "custom_sex": ["Female", "Male"],
            "custom_age": ["45", "62"],
        }
    ).to_csv(uploaded, index=False)

    captured: list[dict] = []

    class FakeEngine:
        def __init__(self, _csv_path, **kwargs):
            captured.append(kwargs)

    monkeypatch.setattr(
        impl_mod, "_require_pkg", lambda: types.SimpleNamespace(SchemaMapEngine=FakeEngine)
    )

    adapter = MetaHarmonizerAdapter(mode="manual")
    adapter._engine_for("input.csv", "omicsmlprepo_cbio", schema_version_path=str(uploaded))

    assert len(captured) == 1
    attrs_df = pd.read_csv(captured[0]["target_schema_path"])
    assert dict(zip(attrs_df["field_name"], attrs_df["is_numeric_field"])) == {
        "custom_sex": "no",
        "custom_age": "yes",
    }
    vals = json.loads(Path(captured[0]["value_dict_path"]).read_text(encoding="utf-8"))
    assert vals == {"custom_sex": ["Female", "Male"]}


def test_uploaded_long_schema_version_passes_directly(tmp_path):
    """An uploaded long target_attrs CSV (with field_name column) is passed directly."""
    long_csv = tmp_path / "custom_long.csv"
    long_csv.write_text("field_name,is_numeric_field\nmy_field,no\n", encoding="utf-8")

    adapter = MetaHarmonizerAdapter(mode="manual")
    target_path, val_path = adapter._resolve_custom_schema_artifacts(str(long_csv), None)
    assert target_path == str(long_csv)
    assert val_path is None


def test_llm_match_suggests_fields_of_the_study_schema_version(tmp_path, monkeypatch):
    """LLM re-match builds its engine from the study's uploaded schema version,
    as harmonization did, not from the built-in registry schema alone."""
    import app.engine_adapter.metaharmonizer_impl as impl_mod

    fake_file = tmp_path / "app" / "engine_adapter" / "metaharmonizer_impl.py"
    monkeypatch.setattr(impl_mod, "__file__", str(fake_file))
    monkeypatch.setattr(_perf, "install_patches", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    version_csv = tmp_path / "custom_v2.csv"
    version_csv.write_text("field_name,is_numeric_field\ncustom_sex,no\n", encoding="utf-8")
    built: list[dict] = []

    class FakeEngine:
        def __init__(self, _csv_path, **kwargs):
            built.append(kwargs)

    class FakeMatcher:
        def __init__(self, engine):
            self.engine = engine

        def match(self, raw_column):
            return [("custom_sex", 0.9, "llm")]

    monkeypatch.setattr(
        impl_mod,
        "_require_pkg",
        lambda: types.SimpleNamespace(SchemaMapEngine=FakeEngine, LLMMatcher=FakeMatcher),
    )

    suggestions = MetaHarmonizerAdapter(mode="manual").llm_match(
        str(tmp_path / "study.csv"),
        "gender",
        "omicsmlprepo_cbio",
        schema_version_path=str(version_csv),
    )

    assert built[0]["target_schema_path"] == str(version_csv)
    assert suggestions == [{"field": "custom_sex", "confidence": 0.9, "reasoning": "llm"}]


def test_offline_runs_build_the_pinned_engine_without_its_nci_client(tmp_path, monkeypatch):
    """No-egress needs no NCI client patch: offline runs pass
    ``nci_ontology=False``, and with it off the pinned engine never creates the
    NCI EVS client. If an engine bump breaks this, re-check no-egress."""
    import inspect

    import app.engine_adapter.metaharmonizer_impl as impl_mod
    from app.engine_adapter import _schema_registry
    from metaharmonizer.models.schema_mapper.engine import SchemaMapEngine

    assert impl_mod._supports_nci_ontology_kwarg(SchemaMapEngine)
    init_src = " ".join(inspect.getsource(SchemaMapEngine.__init__).split())
    assert (
        "self.nci_client = (NCIClientSync(root_fields=self.ontology_roots)"
        " if self.nci_ontology else None)"
    ) in init_src

    monkeypatch.setattr(impl_mod, "__file__", str(tmp_path / "app" / "engine_adapter" / "x.py"))
    monkeypatch.setattr(_schema_registry, "resolve", lambda _k: None)
    monkeypatch.setattr(_perf, "install_patches", lambda: None)
    built: list[object] = []

    class FakeEngine:
        def __init__(self, _csv_path, *_args, nci_ontology=None, **_kwargs):
            built.append(nci_ontology)

    monkeypatch.setattr(
        impl_mod, "_require_pkg", lambda: types.SimpleNamespace(SchemaMapEngine=FakeEngine)
    )
    adapter = MetaHarmonizerAdapter(mode="manual")
    adapter._engine_for("study.csv", "cbio", nci_offline=True)
    adapter._engine_for("study.csv", "cbio", nci_offline=False)

    assert built == [False, None]


def test_nci_clients_share_the_process_wide_cache(monkeypatch):
    from metaharmonizer.utils.ncit_match_utils import NCIClientSync

    monkeypatch.setattr(NCIClientSync, "__init__", NCIClientSync.__init__)
    monkeypatch.setattr(NCIClientSync, "_mh_cache_patched", False, raising=False)
    _perf._patch_nci_client()

    client = NCIClientSync()
    assert client.term2code is _perf._nci_term2code
    assert client.code2category is _perf._nci_code2category


def test_warm_model_uses_upstream_cached_loader(monkeypatch):
    """warm_model must delegate directly to upstream's shared cached loader."""
    from metaharmonizer.models.schema_mapper.config import FIELD_MODEL
    from metaharmonizer.utils import model_loader

    loaded: list[str] = []
    monkeypatch.setattr(
        model_loader,
        "load_sentence_transformer_cached",
        lambda name: loaded.append(name),
    )
    _perf.warm_model()
    assert loaded == [FIELD_MODEL]


def test_txt_tab_separated_upload_is_adapted_to_tsv_for_upstream_engine(tmp_path):
    """Upstream SchemaMapEngine only uses sep='\\t' when input_path ends with
    '.tsv'. Verify .txt uploads are materialized as a temporary .tsv copy."""
    txt_file = tmp_path / "data_clinical_patient.txt"
    txt_file.write_text("PATIENT_ID\tSEX\nP1\tFemale\n", encoding="utf-8")

    with MetaHarmonizerAdapter._engine_input_path(str(txt_file)) as adapted:
        assert adapted.endswith(".tsv")
        df = pd.read_csv(adapted, sep="\t", dtype=str)
        assert list(df.columns) == ["PATIENT_ID", "SEX"]
        assert df.iloc[0]["SEX"] == "Female"
    assert not Path(adapted).exists()
