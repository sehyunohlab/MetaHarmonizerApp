from __future__ import annotations

import functools
import hashlib
import http.server
import os
import tarfile
import threading
from pathlib import Path

import pytest

from scripts import build_kb, graft_efo, kb_probe, package_kb, seed_kb


def test_package_fails_closed_when_assets_are_incomplete(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(package_kb, "_corpus_csvs", lambda: [])
    monkeypatch.setattr(package_kb, "_model_cache_files", lambda: (None, []))
    monkeypatch.setattr(package_kb, "_hf_schema_model", lambda: (None, []))
    monkeypatch.setattr(
        package_kb,
        "installed_kb_issues",
        lambda **_kwargs: ["missing engine database"],
    )
    monkeypatch.setattr(package_kb, "_SCHEMA_CACHE", tmp_path / "missing-cache.json")

    result = package_kb.build_bundle(tmp_path / "bundle.tar.gz", dry_run=True)

    assert result == 1


def test_package_allows_explicit_development_only_incomplete_bundle(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(package_kb, "_corpus_csvs", lambda: [])
    monkeypatch.setattr(package_kb, "_model_cache_files", lambda: (None, []))
    monkeypatch.setattr(package_kb, "_hf_schema_model", lambda: (None, []))
    monkeypatch.setattr(
        package_kb,
        "installed_kb_issues",
        lambda **_kwargs: ["missing engine database"],
    )
    monkeypatch.setattr(package_kb, "_SCHEMA_CACHE", tmp_path / "missing-cache.json")

    result = package_kb.build_bundle(
        tmp_path / "bundle.tar.gz",
        dry_run=True,
        allow_incomplete=True,
    )

    assert result == 0


@pytest.mark.parametrize(
    ("script", "step", "args"),
    [
        (build_kb, "_build_one", ["--only", "bodysite/uberon"]),
        (build_kb, "_build_fields", ["--fields"]),
        (package_kb, "build_bundle", ["-o", "bundle.tar.gz"]),
    ],
    ids=["build_kb", "build_kb --fields", "package_kb"],
)
def test_corpora_are_built_and_packaged_where_the_app_reads_them(monkeypatch, script, step, args) -> None:
    # The engine's own default is ~/.metaharmonizer/data, where the completeness
    # check never looks, so a build of several hours ended as incomplete.
    monkeypatch.setenv("METAHARMONIZER_DATA_DIR", "")
    monkeypatch.delenv("METAHARMONIZER_DATA_DIR")
    used = []
    monkeypatch.setattr(
        script, step, lambda *_args, **_kwargs: used.append(os.getenv("METAHARMONIZER_DATA_DIR")) or 0
    )
    monkeypatch.setattr(build_kb, "installed_kb_issues", lambda **_kwargs: [])

    assert script.main(args) == 0
    assert used == [str(Path(script.__file__).resolve().parents[1] / "data")]


def test_seed_rejects_incomplete_bundle_before_extraction(tmp_path: Path) -> None:
    payload = tmp_path / "placeholder.txt"
    payload.write_text("incomplete", encoding="utf-8")
    bundle = tmp_path / "incomplete.tar.gz"
    with tarfile.open(bundle, "w:gz") as archive:
        archive.add(payload, arcname=payload.name)

    assert seed_kb.seed(bundle, force=False) == 1


def _field_corpus(tmp_path: Path) -> list[Path]:
    root = tmp_path / "fields"
    root.mkdir()
    (root / "units.json").write_text('{"units": {}}', encoding="utf-8")
    (root / "ncit_c25464_descendant_corpus.csv").write_text("label,obo_id\nChile,NCIT:C16427\n", encoding="utf-8")
    return [root / "units.json", root / "ncit_c25464_descendant_corpus.csv"]


def test_package_bundles_the_field_corpora(tmp_path, monkeypatch) -> None:
    cache = tmp_path / "cache.json"
    cache.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(package_kb, "_corpus_csvs", lambda: [])
    monkeypatch.setattr(package_kb, "_field_corpus_files", lambda: _field_corpus(tmp_path))
    monkeypatch.setattr(package_kb, "_model_cache_files", lambda: (None, []))
    monkeypatch.setattr(package_kb, "_hf_schema_model", lambda: (None, []))
    monkeypatch.setattr(package_kb, "installed_kb_issues", lambda **_kwargs: [])
    monkeypatch.setattr(package_kb, "_SCHEMA_CACHE", cache)
    monkeypatch.setattr(package_kb, "_engine_export", lambda dest: dest.write_bytes(b"kb"))

    assert package_kb.build_bundle(tmp_path / "bundle.tar.gz") == 0

    with tarfile.open(tmp_path / "bundle.tar.gz") as archive:
        names = set(archive.getnames())
    assert {"corpus/fields/units.json", "corpus/fields/ncit_c25464_descendant_corpus.csv"} <= names


def test_seed_installs_the_field_corpora(tmp_path, monkeypatch) -> None:
    pytest.importorskip("metaharmonizer")
    bundle = tmp_path / "bundle.tar.gz"
    with tarfile.open(bundle, "w:gz") as archive:
        for path in _field_corpus(tmp_path):
            archive.add(path, arcname=f"corpus/fields/{path.name}")
    monkeypatch.setenv("METAHARMONIZER_DATA_DIR", str(tmp_path / "data"))

    assert seed_kb.seed(bundle, force=False, allow_incomplete=True) == 0

    installed = tmp_path / "data" / "corpus" / "fields"
    assert sorted(p.name for p in installed.iterdir()) == [
        "ncit_c25464_descendant_corpus.csv",
        "units.json",
    ]


@pytest.fixture
def release(tmp_path):
    """A local stand-in for the release download URL: serves ``tmp_path/release``."""
    root = tmp_path / "release"
    root.mkdir()
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield root, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass


def test_download_joins_a_bundle_published_in_parts(release, tmp_path) -> None:
    root, base = release
    payload = bytes(range(256)) * 41
    (root / "kb_offline_bundle.tar.gz.part00").write_bytes(payload[:5000])
    (root / "kb_offline_bundle.tar.gz.part01").write_bytes(payload[5000:])
    (root / "kb_offline_bundle.tar.gz.parts").write_text(
        "kb_offline_bundle.tar.gz.part00\nkb_offline_bundle.tar.gz.part01\n", encoding="utf-8"
    )
    dest = tmp_path / "out" / "kb_offline_bundle.tar.gz"

    seed_kb._download(
        f"{base}/kb_offline_bundle.tar.gz", dest, sha256=hashlib.sha256(payload).hexdigest()
    )

    assert dest.read_bytes() == payload


def test_download_takes_a_whole_bundle_without_a_parts_list(release, tmp_path) -> None:
    root, base = release
    (root / "kb_offline_bundle.tar.gz").write_bytes(b"whole")
    dest = tmp_path / "kb_offline_bundle.tar.gz"

    seed_kb._download(f"{base}/kb_offline_bundle.tar.gz", dest, sha256=hashlib.sha256(b"whole").hexdigest())

    assert dest.read_bytes() == b"whole"


def test_download_refuses_a_parts_list_naming_other_files(release, tmp_path) -> None:
    root, base = release
    (root / "kb_offline_bundle.tar.gz.parts").write_text("../secrets\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="invalid parts list"):
        seed_kb._download(f"{base}/kb_offline_bundle.tar.gz", tmp_path / "out.tar.gz")


_RELEASES = "https://github.com/sehyunohlab/MetaHarmonizerApp/releases/download"
_LATEST = f"{_RELEASES}/kb-latest/kb_offline_bundle.tar.gz"
_PINNED = f"{_RELEASES}/kb-abababababab/kb_offline_bundle.tar.gz"
_OLDER = f"{_RELEASES}/kb-121212121212/kb_offline_bundle.tar.gz"


@pytest.mark.parametrize(
    ("url", "sha256", "source"),
    [
        ("", "AB" * 32, _PINNED),
        (_LATEST, "ab" * 32, _PINNED),  # what .env said before bundles had their own releases
        (_OLDER, "ab" * 32, _PINNED),  # an upgrade changed only the checksum
        (_LATEST, "", _LATEST),
        ("https://mirror.example.org/kb.tar.gz", "ab" * 32, "https://mirror.example.org/kb.tar.gz"),
    ],
)
def test_import_downloads_the_bundle_its_checksum_names(url, sha256, source, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KB_BUNDLE_URL", url)
    monkeypatch.setenv("KB_BUNDLE_SHA256", sha256)
    downloads = []
    monkeypatch.setattr(seed_kb, "_download", lambda url, _dest, *, sha256: downloads.append((url, sha256)))
    monkeypatch.setattr(seed_kb, "seed", lambda *_args, **_kwargs: 0)

    assert seed_kb.main([str(tmp_path / "missing.tar.gz")]) == 0

    assert downloads == [(source, sha256)]


def test_import_refuses_a_local_bundle_that_is_not_the_pinned_one(tmp_path, monkeypatch) -> None:
    bundle = tmp_path / "kb_offline_bundle.tar.gz"
    bundle.write_bytes(b"last quarter's bundle")
    seeded = []
    monkeypatch.setattr(seed_kb, "seed", lambda path, **_kwargs: seeded.append(path) or 0)

    assert seed_kb.main([str(bundle), "--sha256", "ab" * 32]) == 1
    assert seeded == []

    pinned = hashlib.sha256(bundle.read_bytes()).hexdigest().upper()
    assert seed_kb.main([str(bundle), "--sha256", pinned]) == 0
    assert seeded == [bundle]


def test_package_dereferences_hf_snapshot_symlinks_and_skips_blobs(
    tmp_path, monkeypatch
) -> None:
    """Regression guard for KB Refresh failure (run 42480682098): HF cache
    snapshots symlink into ``blobs/``, which caused broken symlinks and 2x
    weight duplication across CI jobs. Packaging must dereference ``snapshots/``
    and ``refs/`` into regular files and skip ``blobs/``."""
    hf_home = tmp_path / "hf_src"
    model_dir = hf_home / "hub" / package_kb._SCHEMA_HF_DIR
    blobs = model_dir / "blobs"
    snap = model_dir / "snapshots" / "rev123"
    refs = model_dir / "refs"
    blobs.mkdir(parents=True)
    snap.mkdir(parents=True)
    refs.mkdir(parents=True)

    blob_file = blobs / "deadbeef"
    blob_file.write_bytes(b"weights-bytes")
    (refs / "main").write_text("rev123\n", encoding="utf-8")
    link = snap / "model.safetensors"
    try:
        link.symlink_to(Path("..") / ".." / "blobs" / "deadbeef")
    except OSError:
        # Windows without symlink privilege: still verifies blobs exclusion and
        # snapshot packaging cleanly.
        link.write_bytes(b"weights-bytes")

    cache = tmp_path / "cache.json"
    cache.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HF_HOME", str(hf_home))
    monkeypatch.setattr(package_kb, "_corpus_csvs", lambda: [])
    monkeypatch.setattr(package_kb, "_field_corpus_files", lambda: [])
    monkeypatch.setattr(package_kb, "_model_cache_files", lambda: (None, []))
    monkeypatch.setattr(package_kb, "installed_kb_issues", lambda **_kwargs: [])
    monkeypatch.setattr(package_kb, "_SCHEMA_CACHE", cache)
    monkeypatch.setattr(package_kb, "_engine_export", lambda dest: dest.write_bytes(b"kb"))

    bundle = tmp_path / "bundle.tar.gz"
    assert package_kb.build_bundle(bundle) == 0

    with tarfile.open(bundle, "r:gz") as archive:
        members = {m.name: m for m in archive.getmembers()}
    snap_member = (
        f"hf_hub/{package_kb._SCHEMA_HF_DIR}/snapshots/rev123/model.safetensors"
    )
    assert snap_member in members
    assert members[snap_member].isfile()  # regular file, never a symlink
    assert not any("/blobs/" in name for name in members)

    # Round-trip through seed_kb into a fresh HF_HOME.
    hf_dst = tmp_path / "hf_dst"
    monkeypatch.setenv("HF_HOME", str(hf_dst))
    monkeypatch.setenv("METAHARMONIZER_DATA_DIR", str(tmp_path / "data_dst"))
    monkeypatch.setattr(seed_kb, "_import_kb", lambda *_a, **_kw: None)
    assert seed_kb.seed(bundle, force=True, allow_incomplete=True) == 0

    restored = (
        hf_dst / "hub" / package_kb._SCHEMA_HF_DIR / "snapshots" / "rev123" / "model.safetensors"
    )
    assert restored.is_file()
    assert restored.read_bytes() == b"weights-bytes"


def test_graft_efo_preserves_fresh_hf_snapshot_and_dereferences_when_empty(tmp_path) -> None:
    """graft_efo must never clobber a freshly warmed schema snapshot with an
    older bundle's hf_hub, and must dereference files (skipping blobs) when
    grafting into an empty HF hub."""
    src = tmp_path / "old_hf"
    old_model = src / package_kb._SCHEMA_HF_DIR
    (old_model / "blobs").mkdir(parents=True)
    (old_model / "blobs" / "abc").write_bytes(b"old-weights")
    (old_model / "snapshots" / "oldrev").mkdir(parents=True)
    (old_model / "snapshots" / "oldrev" / "model.safetensors").write_bytes(b"old-weights")

    # 1. Existing fresh snapshot is preserved untouched.
    fresh_dst = tmp_path / "fresh_hf"
    fresh_snap = fresh_dst / package_kb._SCHEMA_HF_DIR / "snapshots" / "newrev" / "model.safetensors"
    fresh_snap.parent.mkdir(parents=True)
    fresh_snap.write_bytes(b"fresh-weights")
    assert graft_efo._copy_hf_hub(src, fresh_dst) == 0
    assert fresh_snap.read_bytes() == b"fresh-weights"
    assert not (fresh_dst / package_kb._SCHEMA_HF_DIR / "snapshots" / "oldrev").exists()

    # 2. Empty destination gets dereferenced snapshot files without blobs/.
    empty_dst = tmp_path / "empty_hf"
    assert graft_efo._copy_hf_hub(src, empty_dst) == 1
    assert (empty_dst / package_kb._SCHEMA_HF_DIR / "snapshots" / "oldrev" / "model.safetensors").read_bytes() == b"old-weights"
    assert not (empty_dst / package_kb._SCHEMA_HF_DIR / "blobs").exists()


def test_kb_probe_verifies_field_corpora_manifest(tmp_path, monkeypatch) -> None:
    """kb_probe.verify_field_corpora must fail closed when a non-empty unit in
    units.json is missing its CSV/FAISS indexes, and pass when installed."""
    from types import SimpleNamespace
    from app.engine_adapter import _field_corpora, _schema_registry

    fields_dir = tmp_path / "fields"
    fields_dir.mkdir()
    manifest = fields_dir / _field_corpora.MANIFEST
    manifest.write_text('{"units": {"ncit_c123_descendant": {"rows": 5}}}', encoding="utf-8")

    fake_unit = SimpleNamespace(key="ncit_c123_descendant", official=None)
    monkeypatch.setattr(_field_corpora, "units_dir", lambda: fields_dir)
    monkeypatch.setattr(
        _schema_registry, "_discover", lambda: {"demo": {"dictionary_path": "demo.csv"}}
    )
    monkeypatch.setattr(_field_corpora, "schema_units", lambda _keys: [fake_unit])

    monkeypatch.setattr(_field_corpora, "installed", lambda _unit: False)
    issues = kb_probe.verify_field_corpora()
    assert issues == ["missing or corrupt field corpus unit: ncit_c123_descendant"]

    monkeypatch.setattr(_field_corpora, "installed", lambda _unit: True)
    assert kb_probe.verify_field_corpora() == []


def test_dockerfile_torch_cpu_wheel_matches_requirements() -> None:
    """Guard the single-source-of-truth contract read by scripts/install_backend_cpu.sh."""
    import re

    repo = Path(__file__).resolve().parents[3]
    dockerfile = (repo / "backend" / "Dockerfile").read_text(encoding="utf-8")
    reqs = (repo / "backend" / "requirements.txt").read_text(encoding="utf-8")
    ver_match = re.search(r"^ARG\s+TORCH_VERSION=([0-9A-Za-z._-]+)\s*$", dockerfile, re.M)
    assert ver_match, "ARG TORCH_VERSION missing from backend/Dockerfile"
    ver = ver_match.group(1)
    assert f"torch>={ver}" in {line.strip() for line in reqs.splitlines()}
    for arch in ("amd64", "arm64"):
        assert re.search(rf"{arch}\)\s*\\\s*\n\s*torch_wheel=\"https://[^\"]+#sha256=[0-9a-f]{{64}}\"", dockerfile), (
            f"Missing hash-pinned {arch} CPU torch wheel in backend/Dockerfile"
        )
