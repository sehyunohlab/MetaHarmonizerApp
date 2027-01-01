"""A run leaves nothing of the upload in the engine's log or in files."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("metaharmonizer")

# In a fresh process, because the engine's modules take their logger on import.
RUN = """
import sys
import pandas as pd
sys.path.insert(0, sys.argv[1])
from app.engine_adapter.metaharmonizer_impl import MetaHarmonizerAdapter, _require_pkg

engine = object.__new__(_require_pkg().SchemaMapEngine)
engine.df = pd.DataFrame({"UploadedColumn": ["UploadedValue"]})
engine.mode, engine.output_file = "manual", "study.csv"
engine.stage1_match = engine.stage2_match = engine.stage3_match = lambda column: {}
adapter = MetaHarmonizerAdapter(mode="manual")
adapter._engine_for = lambda *args, **kwargs: engine
adapter.harmonize_schema(None, None, csv_path="study.csv", no_egress=True)
print("finished")
"""


def test_a_run_leaves_no_log_line_and_no_file(tmp_path):
    backend = Path(__file__).resolve().parents[2]
    run = subprocess.run(
        [sys.executable, "-c", RUN, str(backend)], cwd=tmp_path, capture_output=True, text=True
    )

    assert "finished" in run.stdout, run.stderr
    assert "UploadedColumn" not in run.stdout + run.stderr
    assert list(tmp_path.iterdir()) == []
