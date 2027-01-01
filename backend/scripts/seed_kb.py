"""Install an offline KB bundle produced by ``scripts.package_kb``.

Reverses the packaging: imports the engine KB into ``KNOWLEDGE_DB_DIR`` and
drops the corpus CSVs + warmed schema cache where the engine reads them, so the
first harmonization runs fully offline instead of re-downloading ontologies.

Usage::

    python -m scripts.seed_kb kb_offline_bundle.tar.gz [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from app.engine_adapter.kb_assets import bundle_member_issues, installed_kb_issues

_BACKEND = Path(__file__).resolve().parents[1]
_SCHEMA_CACHE_DEST = _BACKEND / "data" / "nci_schema_cache.json"


def _align_data_dir_with_adapter() -> None:
    """Point ``METAHARMONIZER_DATA_DIR`` at ``backend/data`` when unset.

    Must mirror ``engine_adapter.metaharmonizer_impl._ensure_upstream_data_dir``:
    the running server relocates the engine's data root to ``backend/data`` when
    the bundled schema files live there, which also moves
    ``corpus/retrieved_ontologies/``. If seeding used the engine's *default*
    root (``~/.metaharmonizer``) the corpus would land where the server never
    looks, and the first harmonization would rebuild it from the network. Set
    the same env var here **before** importing ``metaharmonizer._paths`` so the
    corpus is installed where the server actually reads it.
    """
    if os.environ.get("METAHARMONIZER_DATA_DIR"):
        return
    backend_data = _BACKEND / "data"
    if (backend_data / "schema" / "ncit_descendants.json").exists():
        os.environ["METAHARMONIZER_DATA_DIR"] = str(backend_data)


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    """Extract with path-traversal protection (defense in depth)."""
    dest = dest.resolve()
    for member in tar.getmembers():
        target = (dest / member.name).resolve()
        if not target.is_relative_to(dest):
            raise RuntimeError(f"unsafe path in bundle: {member.name}")
    # filter="data" (py>=3.12) strips unsafe metadata; members already validated.
    tar.extractall(dest, filter="data")  # noqa: S202


def _import_kb(kb_archive: Path, force: bool) -> None:
    cmd = [
        sys.executable, "-m", "metaharmonizer.scripts.knowledge_db",
        "import", str(kb_archive),
    ]
    if force:
        cmd.append("--force")
    subprocess.run(cmd, check=True)


def _hf_hub_root() -> Path:
    """The HuggingFace hub cache root to install the schema model into.
    Honours ``HF_HOME``; falls back to ``~/.cache/huggingface``."""
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _install_tree(src_root: Path, dst_root: Path, force: bool, *, label: str) -> None:
    """Copy a bundled directory tree into ``dst_root``, preserving layout.
    Existing files are kept unless ``--force`` (models are immutable, so a
    present tree is normally already correct)."""
    if not src_root.exists():
        return
    files = [p for p in src_root.rglob("*") if p.is_file()]
    if not files:
        return
    copied = 0
    for p in files:
        dst = dst_root / p.relative_to(src_root)
        if dst.exists() and not force:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        copied += 1
    if copied:
        print(f"[seed] {label}: installed {copied} file(s) -> {dst_root}")
    else:
        print(f"[seed] {label}: already present at {dst_root} (use --force to overwrite)")


_RELEASES = "https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download"


def _bundle_url(url: str | None, sha256: str | None) -> str | None:
    """Where to download the bundle: the release named after its checksum, which
    every published bundle has, unless ``url`` names another place. One of our
    own releases in ``url`` is from an older ``.env``: ``kb-latest`` moves on to
    newer bundles, and ``kb-<checksum>`` stays at the bundle before this one."""
    if sha256 and (not url or url.startswith(f"{_RELEASES}/kb-")):
        return f"{_RELEASES}/kb-{sha256.strip().lower()[:12]}/kb_offline_bundle.tar.gz"
    return url


_PART_NAME = re.compile(r"^[A-Za-z0-9._-]+\.part\d{2}$")


def _part_urls(url: str) -> list[str] | None:
    """The part URLs of a bundle published in parts (GitHub release assets are
    capped at 2 GiB): ``<bundle>.parts`` lists them in order. None when the
    bundle is published whole."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url + ".parts", headers={"User-Agent": "metaharmonizer-seed-kb"})
    try:
        with urllib.request.urlopen(req) as resp:  # noqa: S310
            names = resp.read().decode("utf-8").split()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not names or not all(_PART_NAME.match(name) for name in names):
        raise RuntimeError(f"invalid parts list at {url}.parts: {names}")
    base = url.rsplit("/", 1)[0]
    return [f"{base}/{name}" for name in names]


def _download(url: str, dest: Path, *, sha256: str | None = None) -> None:
    """Stream the bundle from ``url`` (or its parts, in order) to ``dest``
    (atomic, optional sha256 check of the whole bundle).

    Standard-library only, so it works in a bare container with no extra deps.
    Writes to a ``.part`` file and renames on success, so an interrupted run
    never leaves a half-written bundle that looks complete.
    """
    import urllib.request

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    urls = _part_urls(url) or [url]
    print(f"[seed] downloading bundle from {url}" + (f" in {len(urls)} parts" if len(urls) > 1 else ""))
    digest = hashlib.sha256()
    done = 0
    with open(tmp, "wb") as fh:
        for part_url in urls:
            req = urllib.request.Request(part_url, headers={"User-Agent": "metaharmonizer-seed-kb"})
            with urllib.request.urlopen(req) as resp:  # noqa: S310
                total = int(resp.headers.get("Content-Length") or 0)
                start = done
                while True:
                    chunk = resp.read(1 << 20)  # 1 MiB
                    if not chunk:
                        break
                    fh.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if total:
                        print(
                            f"\r[seed]   {(done - start) // (1 << 20)}/{total // (1 << 20)} MiB "
                            f"({(done - start) * 100 // total}%)",
                            end="",
                            flush=True,
                        )
            if total:
                print()
    if sha256 and digest.hexdigest().lower() != sha256.strip().lower():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(
            f"bundle sha256 mismatch: expected {sha256}, got {digest.hexdigest()}"
        )
    tmp.replace(dest)
    print(f"[seed] downloaded {done // (1 << 20)} MiB -> {dest}")


def seed(bundle: Path, *, force: bool, allow_incomplete: bool = False) -> int:
    if not bundle.exists():
        print(f"[seed] bundle not found: {bundle}", file=sys.stderr)
        return 1

    _align_data_dir_with_adapter()
    from metaharmonizer._paths import RETRIEVED_ONTOLOGIES_DIR

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        with tarfile.open(bundle, "r:gz") as tar:
            issues = bundle_member_issues({member.name for member in tar.getmembers()})
            if issues and not allow_incomplete:
                for issue in issues:
                    print(f"[seed] ERROR: {issue}", file=sys.stderr)
                return 1
            _safe_extract(tar, tmp_path)

        kb_archive = tmp_path / "kb.mhkb.tar.gz"
        if kb_archive.exists():
            print("[seed] importing engine KB ...")
            _import_kb(kb_archive, force)
        else:
            print("[seed] WARNING: no kb.mhkb.tar.gz in bundle", file=sys.stderr)

        # Corpus CSVs -> DATA_DIR so the engine loads instead of rebuilding.
        src_corpus = tmp_path / "corpus" / "retrieved_ontologies"
        if src_corpus.exists():
            RETRIEVED_ONTOLOGIES_DIR.mkdir(parents=True, exist_ok=True)
            for csv in sorted(src_corpus.glob("*_corpus.csv")):
                dst = RETRIEVED_ONTOLOGIES_DIR / csv.name
                if dst.exists() and not force:
                    print(f"[seed] exists, skipping (use --force): {dst.name}")
                    continue
                shutil.copy2(csv, dst)
                print(f"[seed] corpus -> {dst}")

        # Per-field corpora (their tables and indexes came with the engine KB).
        from app.engine_adapter._field_corpora import units_dir

        _install_tree(tmp_path / "corpus" / "fields", units_dir(), force, label="field corpora")

        # Warmed schema cache -> backend/data so the schema stage starts warm.
        src_cache = tmp_path / "nci_schema_cache.json"
        if src_cache.exists():
            if _SCHEMA_CACHE_DEST.exists() and not force:
                print("[seed] schema cache exists, skipping (use --force)")
            else:
                _SCHEMA_CACHE_DEST.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_cache, _SCHEMA_CACHE_DEST)
                print(f"[seed] schema cache -> {_SCHEMA_CACHE_DEST}")

        # Engine ontology models (e.g. sap-bert) -> MODEL_CACHE_DIR, so the
        # ontology stage loads embeddings from disk under HF_HUB_OFFLINE=1.
        from metaharmonizer._paths import MODEL_CACHE_DIR

        _install_tree(tmp_path / "model_cache", MODEL_CACHE_DIR, force, label="model")

        # Schema model (all-MiniLM-L6-v2) -> HuggingFace hub cache.
        _install_tree(tmp_path / "hf_hub", _hf_hub_root(), force, label="hf-model")

    if not allow_incomplete:
        issues = installed_kb_issues()
        if issues:
            for issue in issues:
                print(f"[seed] ERROR: {issue}", file=sys.stderr)
            return 1
    print("[seed] done — instance is seeded for offline operation.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install an offline KB bundle, downloading it first when missing."
    )
    parser.add_argument(
        "bundle",
        nargs="?",
        default=os.getenv("KB_BUNDLE_PATH", "kb_offline_bundle.tar.gz"),
        help="Local path to the bundle (downloaded here when missing). May also be an http(s) URL.",
    )
    parser.add_argument(
        "--url",
        default=os.getenv("KB_BUNDLE_URL"),
        help="Download the bundle from this URL when the local file is missing "
        "(default: $KB_BUNDLE_URL, else the release named after the checksum).",
    )
    parser.add_argument(
        "--sha256",
        default=os.getenv("KB_BUNDLE_SHA256"),
        help="Expected sha256 for an integrity check (default: $KB_BUNDLE_SHA256).",
    )
    parser.add_argument("--force", action="store_true",
                        help="Overwrite existing KB / corpus / cache / models.")
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="Permit a development-only bundle with missing required assets.",
    )
    args = parser.parse_args(argv)

    # The positional may be a URL directly (convenience).
    url = args.url
    bundle_arg = str(args.bundle)
    if bundle_arg.startswith(("http://", "https://")):
        url = bundle_arg
        bundle = Path(os.getenv("KB_BUNDLE_PATH", "kb_offline_bundle.tar.gz"))
    else:
        bundle = Path(bundle_arg)

    if not bundle.exists():
        url = _bundle_url(url, args.sha256)
        if url:
            _download(url, bundle, sha256=args.sha256)
        else:
            print(
                "[seed] bundle not found, and neither $KB_BUNDLE_SHA256 nor $KB_BUNDLE_URL "
                f"says where to download it: {bundle}",
                file=sys.stderr,
            )
            return 1
    elif args.sha256:
        with open(bundle, "rb") as fh:
            actual = hashlib.file_digest(fh, "sha256").hexdigest()
        if actual != args.sha256.strip().lower():
            print(
                f"[seed] {bundle} is not the bundle $KB_BUNDLE_SHA256 names: expected {args.sha256}, "
                f"got {actual}. Delete it to download that one, or set its own checksum.",
                file=sys.stderr,
            )
            return 1
    return seed(bundle, force=args.force, allow_incomplete=args.allow_incomplete)


if __name__ == "__main__":
    raise SystemExit(main())
