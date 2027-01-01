"""MetaHarmonizerAdapter — wraps the upstream ``metaharmonizer`` package.

The ONLY file allowed to ``import metaharmonizer`` (enforced by
``scripts/check_engine_boundary.py``). Selected via ``ENGINE_IMPL=metaharmonizer``.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import inspect
import json
import logging
import math
import os
import re
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator

import pandas as pd

from app.core.auto_accept import auto_accept_status

from .types import EngineHealth

logger = logging.getLogger(__name__)
_MISSING_CELLS = {"", "na", "nan", "none", "null"}


def _supports_nci_ontology_kwarg(engine_cls: Any) -> bool:
    try:
        return "nci_ontology" in inspect.signature(engine_cls.__init__).parameters
    except (TypeError, ValueError):
        return False


_INSTALL_HINT = (
    "The 'metaharmonizer' package is not installed. Add\n"
    "  metaharmonizer @ git+https://github.com/shbrief/MetaHarmonizer@<sha>\n"
    "to backend/requirements.txt, then `pip install -r backend/requirements.txt`."
)

# Upstream reads schema files under ``$METAHARMONIZER_DATA_DIR/schema/``; fall
# back to the dashboard-owned copy so a fresh checkout works without config.
def _ensure_upstream_data_dir() -> None:
    if os.environ.get("METAHARMONIZER_DATA_DIR"):
        return
    here = Path(__file__).resolve()
    backend_data = here.parents[2] / "data"  # backend/data
    if (backend_data / "schema" / "ncit_descendants.json").exists():
        os.environ["METAHARMONIZER_DATA_DIR"] = str(backend_data)


def _engine_logger(*_args: Any, **_kwargs: Any) -> logging.Logger:
    """The logger every engine class gets. The engine's own writes uploaded column
    names and values, to the console and to ``out.log``; this one passes on only
    its errors."""
    log = logging.getLogger("app.engine")
    log.setLevel(logging.ERROR)
    return log


def _require_pkg():
    try:
        _ensure_upstream_data_dir()
        import metaharmonizer  # noqa: F401  ← the one allowed import
    except ImportError as exc:  # pragma: no cover — environment-dependent
        raise RuntimeError(_INSTALL_HINT) from exc
    from metaharmonizer.custom_logger.custom_logger import CustomLogger

    CustomLogger.custlogger = _engine_logger
    return metaharmonizer


class MetaHarmonizerAdapter:
    """Wraps the upstream pip-installed engine."""

    name = "metaharmonizer"

    def __init__(self, *, mode: str | None = None, top_k: int = 5):
        if mode is None:
            mode = "auto" if os.getenv("GEMINI_API_KEY") else "manual"
        self._mode = mode
        self._top_k = top_k
        # The engine's bundled preset, used only when no registry schema is
        # installed (see _schema_key); the engine's own default is "gdc".
        self._schema = os.getenv("ENGINE_TARGET_SCHEMA", "cbio")

    def _schema_key(self, target_schema: str | None) -> str:
        """The curator's chosen target schema if installed, else the installed
        default (the lab's curated cBioPortal vocabulary), else the preset."""
        from . import _schema_registry

        if _schema_registry.is_valid(target_schema):
            return str(target_schema)
        if _schema_registry.available_schemas():
            return _schema_registry.default_key()
        return self._schema

    # ------------------------------------------------------------------
    def _alias_dict_path(
        self, base_alias_path: str | None = None, *, schema_key: str | None = None
    ) -> str | None:
        """Column-name alias dictionary path for the schema mapper.

        With no admin upload, returns ``base_alias_path`` (so registry schemas
        keep their matched alias dict and presets use their bundled alias dict).
        When an admin has uploaded/added custom aliases in
        ``data/schema/aliases/current.alias.csv``, the upload is **merged** with
        the target's built-in aliases into a per-schema merged file (without
        mutating any tracked registry files). Uploaded rows win on conflicts.
        """
        base = Path(__file__).resolve().parents[2] / "data" / "schema" / "aliases"
        admin = base / "current.alias.csv"
        if not admin.exists():
            return base_alias_path

        safe_key = re.sub(r"[^a-zA-Z0-9_-]+", "_", schema_key or self._schema).strip("_") or "default"
        merged = base / f"merged.{safe_key}.alias.csv"
        try:
            needs_build = not merged.exists() or merged.stat().st_mtime < admin.stat().st_mtime
            if not needs_build and base_alias_path and Path(base_alias_path).exists():
                needs_build = merged.stat().st_mtime < Path(base_alias_path).stat().st_mtime
            if needs_build:
                self._build_merged_alias(admin, merged, base_alias_path=base_alias_path)
            return str(merged)
        except Exception as exc:  # noqa: BLE001 — fall back to admin-only aliases
            logger.warning(
                "Failed to build merged alias dictionary %s; falling back to %s: %s",
                merged,
                admin,
                exc,
            )
            return str(admin)

    def _build_merged_alias(
        self, admin_path: Path, merged_path: Path, *, base_alias_path: str | None = None
    ) -> None:
        """Concatenate the target/preset built-in aliases with the admin upload,
        de-duplicating by (normalized alias, field_name) so custom rows augment
        the built-ins without mutating tracked registry files."""
        frames = []
        if base_alias_path and Path(base_alias_path).exists():
            frames.append(pd.read_csv(base_alias_path))
        elif base_alias_path is None:
            try:
                _require_pkg()
                from metaharmonizer.models.schema_mapper import config as cfg

                preset = cfg.resolve_schema_preset(self._schema)
                preset_path = preset.get("alias_dict_path") if preset else None
                if preset_path and Path(preset_path).exists():
                    frames.append(pd.read_csv(preset_path))
            except Exception as exc:  # noqa: BLE001 — preset unavailable → admin-only merge
                logger.warning(
                    "Preset alias dictionary unavailable for schema '%s': %s",
                    self._schema,
                    exc,
                )

        admin_df = pd.read_csv(admin_path)  # columns: source, field_name
        if "is_numeric_field" not in admin_df.columns:
            admin_df["is_numeric_field"] = ""
        frames.append(admin_df)

        out = pd.concat(frames, ignore_index=True)
        # De-dup on the (alias, field) pair — never on alias alone: the engine
        # supports one alias mapping to several fields, so collapsing by alias
        # would silently drop built-in coverage. keep="last" lets an uploaded
        # row win an exact-pair clash.
        out["_k"] = out["source"].astype(str).str.strip().str.lower()
        out = (
            out.drop_duplicates(subset=["_k", "field_name"], keep="last")
            .drop(columns=["_k"])
        )
        merged_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = merged_path.with_suffix(".csv.tmp")
        out.to_csv(tmp, index=False)
        os.replace(tmp, merged_path)

    @staticmethod
    def _default_curated_meta_path() -> Path:
        return Path(__file__).resolve().parents[3] / "metadata_samples" / "curated_meta.csv"

    def _resolve_custom_schema_artifacts(
        self,
        schema_version_path: str | None,
        registry_entry: dict[str, Any] | None,
    ) -> tuple[str | None, str | None]:
        """Resolve an admin-uploaded ``SchemaVersion`` CSV into engine-ready
        ``(target_schema_path, value_dict_path)`` overrides, if applicable.

        Returns ``(None, None)`` when ``schema_version_path`` points to the
        legacy fallback ``metadata_samples/curated_meta.csv`` (for seeded v1
        rows) or already matches the registry's built-in target CSV.
        """
        if not schema_version_path:
            return None, None
        src = Path(schema_version_path)
        if not src.is_file():
            return None, None

        resolved_src = src.resolve()

        if registry_entry:
            if resolved_src == self._default_curated_meta_path().resolve():
                return None, None
            reg_path = registry_entry.get("target_schema_path")
            if reg_path and resolved_src == Path(reg_path).resolve():
                return None, None

        df = pd.read_csv(resolved_src, dtype=str, keep_default_na=False)
        if "field_name" in df.columns:
            # Already in long target_attrs format (field_name[, is_numeric_field]).
            return str(resolved_src), None

        # Wide curated-fields CSV (each column is a curated target field and its
        # non-empty cells are allowed values): compile deterministically into
        # target_attrs.csv + allowed_values.json under versions/.compiled/.
        digest = hashlib.sha256(resolved_src.read_bytes()).hexdigest()[:12]
        compiled_dir = (
            Path(__file__).resolve().parents[2]
            / "data"
            / "schema"
            / "versions"
            / ".compiled"
        )
        compiled_dir.mkdir(parents=True, exist_ok=True)
        attrs_path = compiled_dir / f"{resolved_src.stem}.{digest}.target_attrs.csv"
        values_path = compiled_dir / f"{resolved_src.stem}.{digest}.values.json"

        if not attrs_path.exists():
            attr_rows: list[dict[str, str]] = []
            allowed: dict[str, list[str]] = {}
            for col in df.columns:
                field_name = str(col).strip()
                if not field_name:
                    continue
                vals = sorted(
                    {
                        str(v).strip()
                        for v in df[col].tolist()
                        if str(v).strip().lower() not in _MISSING_CELLS
                    }
                )
                is_num = False
                if vals:
                    try:
                        is_num = all(math.isfinite(float(v)) for v in vals)
                    except ValueError:
                        is_num = False
                attr_rows.append(
                    {
                        "field_name": field_name,
                        "is_numeric_field": "yes" if is_num else "no",
                    }
                )
                if vals and not is_num:
                    allowed[field_name] = vals
            tmp_attrs = attrs_path.with_suffix(".csv.tmp")
            pd.DataFrame(attr_rows, columns=["field_name", "is_numeric_field"]).to_csv(
                tmp_attrs, index=False
            )
            os.replace(tmp_attrs, attrs_path)
            if allowed:
                tmp_vals = values_path.with_suffix(".json.tmp")
                tmp_vals.write_text(
                    json.dumps(allowed, indent=2, sort_keys=True), encoding="utf-8"
                )
                os.replace(tmp_vals, values_path)

        return str(attrs_path), (str(values_path) if values_path.exists() else None)

    @staticmethod
    @contextmanager
    def _engine_input_path(csv_path: str) -> Iterator[str]:
        """Adapt tab-separated ``.txt`` uploads for upstream ``SchemaMapEngine``.

        Upstream ``SchemaMapEngine.__init__`` switches to ``sep='\\t'`` only when
        ``input_path.endswith('.tsv')`` and otherwise parses with ``sep=','``.
        When a curator uploads a cBioPortal/tab-separated ``.txt`` file, give
        the engine a temporary ``.tsv`` copy so column headers stay intact.
        """
        src = Path(csv_path)
        if src.suffix.lower() != ".txt":
            yield csv_path
            return
        with tempfile.TemporaryDirectory(prefix="mh_tsv_") as tmp_dir:
            tsv_path = Path(tmp_dir) / f"{src.stem}.tsv"
            shutil.copyfile(src, tsv_path)
            yield str(tsv_path)

    @lru_cache(maxsize=2)
    def _engine_for(
        self,
        csv_path: str,
        schema_key: str,
        schema_version_path: str | None = None,
        nci_offline: bool = False,
    ):
        pkg = _require_pkg()
        from . import _perf, _schema_registry

        _perf.install_patches()
        SchemaMapEngine = pkg.SchemaMapEngine  # type: ignore[attr-defined]
        sch = _schema_registry.resolve(schema_key)
        custom_schema_path, custom_values_path = self._resolve_custom_schema_artifacts(
            schema_version_path, sch
        )
        nci_kwargs: dict[str, Any] = {}
        if _supports_nci_ontology_kwarg(SchemaMapEngine) and nci_offline:
            nci_kwargs["nci_ontology"] = False

        if custom_schema_path:
            kwargs: dict[str, Any] = {
                "target_schema_path": custom_schema_path,
                "mode": self._mode,
                "top_k": self._top_k,
                **nci_kwargs,
            }
            alias_path = self._alias_dict_path(
                sch.get("alias_dict_path") if sch else None,
                schema_key=schema_key,
            )
            if alias_path:
                kwargs["alias_dict_path"] = alias_path
            value_path = custom_values_path or (sch.get("value_dict_path") if sch else None)
            if value_path:
                kwargs["value_dict_path"] = value_path
            return SchemaMapEngine(csv_path, **kwargs)

        if sch and sch.get("target_schema_path"):
            # A SchemaRegistry-installed target schema (GDC / cBioPortal / cMD /
            # …): pass explicit paths so the engine maps into it, merging any
            # admin custom aliases cleanly on top of its matched alias dict.
            kwargs = {
                "target_schema_path": sch["target_schema_path"],
                "mode": self._mode,
                "top_k": self._top_k,
                **nci_kwargs,
            }
            alias_path = self._alias_dict_path(
                sch.get("alias_dict_path"), schema_key=schema_key
            )
            if alias_path:
                kwargs["alias_dict_path"] = alias_path
            if sch.get("value_dict_path"):
                kwargs["value_dict_path"] = sch["value_dict_path"]
            return SchemaMapEngine(csv_path, **kwargs)
        # Fallback: treat the key as a bundled preset name (cbio / gdc).
        return SchemaMapEngine(
            csv_path,
            schema_key,
            mode=self._mode,
            top_k=self._top_k,
            alias_dict_path=self._alias_dict_path(None, schema_key=schema_key),
            **nci_kwargs,
        )

    # ------------------------------------------------------------------
    # EngineProtocol methods
    # ------------------------------------------------------------------
    def harmonize_schema(
        self,
        raw_df: pd.DataFrame,
        curated_df: pd.DataFrame,
        *,
        csv_path: str | None = None,
        target_schema: str | None = None,
        schema_version_path: str | None = None,
        no_egress: bool = False,
    ) -> list[dict[str, Any]]:
        if not csv_path:
            raise ValueError("metaharmonizer adapter requires csv_path")
        from . import _perf

        effective_offline = bool(no_egress or _perf.is_nci_offline())
        with self._engine_input_path(csv_path) as engine_path:
            engine = self._engine_for(
                engine_path,
                self._schema_key(target_schema),
                schema_version_path=schema_version_path,
                nci_offline=effective_offline,
            )
            # Each run also saves its result, which would outlive the study.
            engine.output_file = os.devnull
            raw = engine.run_schema_mapping()
        # Persist new NCI EVS lookups so later studies reuse them (skipped when
        # offline since no remote calls were made).
        if not effective_offline:
            _perf.save_nci_cache()
        return [self._to_dashboard_row(r) for r in raw.to_dict(orient="records")]

    def map_values(
        self,
        raw_df: pd.DataFrame,
        schema_mappings: list[dict[str, Any]],
        target_schema: str | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        # Value-to-ontology mapping (F-11). Through OntoMapEngine when
        # ONTOLOGY_ENGINE=1: fields whose target schema's dictionary names a
        # corpus against it, and the engine's own corpora (NCIt disease and
        # treatment, body sites); otherwise (and on any failure or missing
        # corpus) the curated dictionary.
        from app.services.harmonizer import run_ontology_mapping

        from . import _ontology

        if not _ontology.engine_enabled():
            return run_ontology_mapping(raw_df, schema_mappings)

        try:
            pkg = _require_pkg()
            engine_rows, handled = _ontology.map_values_via_engine(
                pkg, raw_df, schema_mappings, target_schema, progress
            )
        except Exception:  # noqa: BLE001 — never let the engine path break mapping
            return run_ontology_mapping(raw_df, schema_mappings)

        # Dictionary fallback for the fields the engine didn't cover.
        remaining = [
            m
            for m in schema_mappings
            if (m.get("curator_field") or m.get("matched_field") or "").strip().lower()
            not in handled
        ]
        fallback_rows = run_ontology_mapping(raw_df, remaining) if remaining else []
        return engine_rows + fallback_rows

    def llm_match(
        self,
        csv_path: str,
        raw_column: str,
        target_schema: str | None = None,
        schema_version_path: str | None = None,
    ) -> list[dict[str, Any]]:
        if not os.getenv("GEMINI_API_KEY"):
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to the backend .env to use "
                "on-demand LLM matching."
            )
        pkg = _require_pkg()

        # engine >=0.4.0: LLMMatcher moved to the stage-4 matchers module.
        try:
            LLMMatcher = pkg.LLMMatcher  # type: ignore[attr-defined]
        except AttributeError:
            from metaharmonizer.models.schema_mapper.matchers.stage4_matchers import (
                LLMMatcher,
            )
        # Suggest fields of the schema version the study was mapped against.
        from . import _perf

        effective_offline = _perf.is_nci_offline()
        with self._engine_input_path(csv_path) as engine_path:
            engine = self._engine_for(
                engine_path,
                self._schema_key(target_schema),
                schema_version_path=schema_version_path,
                nci_offline=effective_offline,
            )
            matcher = LLMMatcher(engine)
            return [
                {"field": f, "confidence": round(float(s), 4), "reasoning": src}
                for (f, s, src) in matcher.match(raw_column)
            ]

    def pre_warm(self) -> None:
        # Pay the import + model-load cost at startup, not on the first user
        # request, and install the shared-model / persistent-NCI-cache patches
        # so every study after the first is fast.
        _require_pkg()
        from . import _perf

        _perf.install_patches()
        _perf.warm_model()
        # Warm the NCI EVS cache so the first upload skips ~90s of cold API calls.
        self._warm_nci_cache()

    def _warm_nci_cache(self) -> None:
        """Populate + persist the NCI cache by harmonizing a sample CSV.

        Best-effort and never raises. Controlled by ``ENGINE_WARM_SAMPLE``:
        a CSV path to use, or ``off``/``0``/``false``/``none`` to disable. When
        unset, falls back to the bundled ``metadata_samples/new_meta.csv``.
        Skipped when strict no-egress mode (``NCI_OFFLINE_ONLY``) is active.
        """
        from . import _perf

        if _perf.is_nci_offline():
            return
        flag = os.getenv("ENGINE_WARM_SAMPLE")
        if flag and flag.strip().lower() in {"off", "0", "false", "none"}:
            return
        sample = Path(flag) if flag else self._default_warm_sample()
        if sample is None or not sample.exists():
            return
        try:
            df = pd.read_csv(sample, dtype=str)
            self.harmonize_schema(df, None, csv_path=str(sample))
        except Exception:  # pragma: no cover — warming must never break startup
            pass

    @staticmethod
    def _default_warm_sample() -> Path | None:
        here = Path(__file__).resolve()
        candidate = here.parents[3] / "metadata_samples" / "new_meta.csv"
        return candidate if candidate.exists() else None

    def health(self) -> EngineHealth:
        from . import schema_dicts

        ref = schema_dicts.engine_ref_fingerprint()
        try:
            pkg = _require_pkg()
            version = getattr(pkg, "__version__", "unknown")
            return EngineHealth(
                ok=True,
                name=self.name,
                version=str(version),
                engine_ref=ref,
                loaded_models=["all-MiniLM-L6-v2"],
            )
        except RuntimeError as exc:
            return EngineHealth(
                ok=False,
                name=self.name,
                version="not-installed",
                engine_ref=ref,
                warnings=[str(exc)],
            )

    # ------------------------------------------------------------------
    # Translation — the ONE place that knows upstream column names.
    # ------------------------------------------------------------------
    @staticmethod
    def _is_missing(value: Any) -> bool:
        """True for None, empty string, or NaN float (NaN never equals itself)."""
        if value is None or value == "":
            return True
        if isinstance(value, float) and math.isnan(value):
            return True
        return False

    @staticmethod
    def _to_score(value: Any) -> float:
        """Coerce a possibly-missing/NaN score to a finite float in [0, 1].

        Stage-3 similarity can land slightly above 1.0, so clamp to keep
        confidence a true [0, 1] fraction for thresholds and the UI.
        """
        if MetaHarmonizerAdapter._is_missing(value):
            return 0.0
        try:
            f = float(value)
        except (TypeError, ValueError):
            return 0.0
        if math.isnan(f) or math.isinf(f):
            return 0.0
        return max(0.0, min(1.0, f))

    @staticmethod
    def _to_dashboard_row(raw: dict[str, Any]) -> dict[str, Any]:
        """Map one upstream row dict to the dashboard's expected shape."""
        match1 = raw.get("match1")
        matched_field = None if MetaHarmonizerAdapter._is_missing(match1) else str(match1)
        confidence = MetaHarmonizerAdapter._to_score(raw.get("match1_score"))

        alternatives = []
        for i in range(2, 6):
            m = raw.get(f"match{i}")
            if MetaHarmonizerAdapter._is_missing(m):
                continue
            alternatives.append(
                {
                    "field": str(m),
                    "score": round(
                        MetaHarmonizerAdapter._to_score(raw.get(f"match{i}_score")), 4
                    ),
                    "method": str(raw.get("method", "")),
                }
            )

        stage_raw = raw.get("stage")
        stage = "unmapped" if MetaHarmonizerAdapter._is_missing(stage_raw) else str(stage_raw)
        if stage == "invalid":
            status = "rejected"
        else:
            status = auto_accept_status(confidence)

        method_raw = raw.get("method", "")
        method = "" if MetaHarmonizerAdapter._is_missing(method_raw) else str(method_raw)

        query_raw = raw.get("query", "")
        query = "" if MetaHarmonizerAdapter._is_missing(query_raw) else str(query_raw)

        return {
            "raw_column": query,
            "matched_field": matched_field,
            "confidence_score": round(confidence, 4),
            "stage": stage,
            "method": method,
            "alternatives": alternatives,
            "status": status,
        }
