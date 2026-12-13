"""
Upload safety guard (spec §6.4) and the one parser for stored study uploads.

A single byte-size guard against a runaway upload filling the disk / OOMing the
box — this is server safety, not a study-scale ceiling.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pandas as pd

from app.core.errors import AppError


class PayloadTooLargeError(AppError):
    code = "PAYLOAD_TOO_LARGE"
    status_code = 413


def check_upload_size(num_bytes: int, max_mb: int) -> None:
    limit = max_mb * 1024 * 1024
    if num_bytes > limit:
        raise PayloadTooLargeError(
            f"Upload exceeds the {max_mb} MB limit.",
            details={"size_bytes": num_bytes, "limit_bytes": limit},
        )


def read_study_frame(
    path: str | Path,
    name: str,
    *,
    text: bool = False,
    keep_default_na: bool = True,
    usecols: Sequence[str] | Callable[[str], bool] | None = None,
) -> pd.DataFrame:
    """Parse a stored study upload: tab-separated when ``name`` (its file name,
    storage key or suffix) ends in .tsv or .txt, comma-separated otherwise.

    ``text=True`` keeps every cell as uploaded text (``keep_default_na=False``
    also keeps blanks and ``NA`` as text); otherwise pandas infers each column's
    type from the whole file.
    """
    sep = "\t" if str(name).lower().endswith((".tsv", ".txt")) else ","
    if text:
        return pd.read_csv(
            path, sep=sep, usecols=usecols, dtype=str, keep_default_na=keep_default_na
        )
    return pd.read_csv(path, sep=sep, usecols=usecols, low_memory=False)
