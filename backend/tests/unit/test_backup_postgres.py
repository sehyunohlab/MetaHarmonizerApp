from __future__ import annotations

import os
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts import backup_postgres as backup

# b"database", encrypted by the release before files were backed up, with the
# key bytes(range(32)).
OLD_BACKUP = bytes.fromhex(
    "4d48424b3100b6e2f5f07a87ec24f05c7ae815e9472dc43b416ca0d3abd8fce9f94c8d6a2296822392bd"
)
OLD_METADATA = {"sha256": "423a", "encryption": "AES-256-GCM"}
FILES = {
    "uploads/cohort_1a2b3c4d.csv": b"patient,site\nP1,lung\n" * 100_000,
    "schema/versions/curated_20260101.csv": b"field_name\nbody_site\n",
    "schema/aliases/current.alias.csv": b"source,field_name\nsite,body_site\n",
}
# Built by the app from the files above.
CACHES = {
    "schema/versions/.compiled/curated_20260101.values.json": b"{}",
    "schema/aliases/merged.cmd.alias.csv": b"source,field_name\nsite,body_site\n",
}


def _name(stamp: datetime) -> str:
    return f"postgres/metaharmonizer/metaharmonizer-{stamp.strftime('%Y%m%dT%H%M%SZ')}.dump.enc"


class _Bucket:
    """The S3 calls the script makes, answered from memory."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}

    def upload_file(self, path, _bucket, key, ExtraArgs):
        self.objects[key] = (Path(path).read_bytes(), ExtraArgs["Metadata"])

    def download_file(self, _bucket, key, path):
        Path(path).write_bytes(self.objects[key][0])

    def head_object(self, Bucket, Key):
        # As a server written in Go sends them: Key-Fingerprint.
        return {"Metadata": {name.title(): value for name, value in self.objects[Key][1].items()}}

    def get_paginator(self, _operation):
        return self

    def paginate(self, Bucket, Prefix):
        yield {"Contents": [{"Key": key} for key in self.objects if key.startswith(Prefix)]}

    def delete_objects(self, Bucket, Delete):
        for item in Delete["Objects"]:
            del self.objects[item["Key"]]
        return {}


def _data_dir(root: Path, files: dict[str, bytes]) -> Path:
    """What the API's three volumes hold, each with the marker Compose adds."""
    for store in backup.FILE_STORES:
        (root / store).mkdir(parents=True)
        (root / store / ".initialized").touch()
    for name, content in files.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_bytes(content)
    return root


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.name != ".initialized"
    }


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A host with files and a key; its database is the bytes b"dump"."""
    key_file = tmp_path / "backup.key"
    host = SimpleNamespace(
        bucket=_Bucket(), fingerprint=backup.generate_key(key_file), restored=None
    )

    def restore_dump(dump, target, _temp):
        host.restored = (target.database, dump.read_bytes())

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://mh:pw@postgres:5432/metaharmonizer")
    monkeypatch.setenv("BACKUP_R2_BUCKET", "backups")
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY_FILE", str(key_file))
    monkeypatch.setattr(backup, "DATA_DIR", _data_dir(tmp_path / "lost-host", FILES | CACHES))
    monkeypatch.setattr(backup, "_r2_client", lambda: host.bucket)
    monkeypatch.setattr(backup, "_dump_database", lambda _db, path: path.write_bytes(b"dump"))
    monkeypatch.setattr(backup, "_restore_dump", restore_dump)
    return host


@pytest.fixture
def new_host(host, tmp_path, monkeypatch):
    """Lose the files after a backup: an empty host, the same bucket and key."""
    backup.backup()
    monkeypatch.setattr(backup, "DATA_DIR", _data_dir(tmp_path / "new-host", {}))
    return host


def test_encrypt_decrypt_round_trip(tmp_path):
    source = tmp_path / "source.dump"
    encrypted = tmp_path / "source.dump.enc"
    restored = tmp_path / "restored.dump"
    source.write_bytes((b"postgres-data\0" * 100_000) + b"end")
    key = bytes(range(32))

    digest = backup.encrypt_file(source, encrypted, key)
    backup.decrypt_file(encrypted, restored, key)

    assert restored.read_bytes() == source.read_bytes()
    assert len(digest) == 64
    assert source.read_bytes() not in encrypted.read_bytes()


def test_tampered_backup_is_rejected(tmp_path):
    source = tmp_path / "source.dump"
    encrypted = tmp_path / "source.dump.enc"
    restored = tmp_path / "restored.dump"
    source.write_bytes(b"database")
    key = bytes(range(32))
    backup.encrypt_file(source, encrypted, key)
    damaged = bytearray(encrypted.read_bytes())
    damaged[-backup.TAG_SIZE - 1] ^= 1
    encrypted.write_bytes(damaged)

    with pytest.raises(RuntimeError, match="key does not fit this backup"):
        backup.decrypt_file(encrypted, restored, key)


def test_restore_sql_removes_only_unsupported_transaction_timeout(tmp_path):
    source = tmp_path / "raw.sql"
    destination = tmp_path / "restore.sql"
    source.write_bytes(
        b"SET statement_timeout = 0;\n"
        b"SET transaction_timeout = 0;\n"
        b"SET lock_timeout = 0;\n"
        b"SELECT 'SET transaction_timeout = 0;';\n"
    )

    removed = backup._write_compatible_restore_sql(source, destination)

    assert removed == 1
    assert destination.read_bytes() == (
        b"SET statement_timeout = 0;\n"
        b"SET lock_timeout = 0;\n"
        b"SELECT 'SET transaction_timeout = 0;';\n"
    )


def test_retention_keeps_daily_weekly_monthly_tiers():
    now = datetime(2026, 8, 8, 2, tzinfo=timezone.utc)
    keys = [_name(now - timedelta(days=day)) for day in range(400)]

    kept = backup.retention_keys(keys, now=now)

    daily = {_name(now - timedelta(days=day)) for day in range(7)}
    assert daily <= kept
    assert len(kept) <= 23
    assert any("202509" in key for key in kept)


def test_retention_keeps_the_pre_deploy_backup_through_a_same_day_rollback():
    day = datetime(2026, 8, 8, tzinfo=timezone.utc)
    nightly = [_name(day - timedelta(days=back) + timedelta(hours=2)) for back in range(3)]
    deploy, rollback = _name(day + timedelta(hours=10)), _name(day + timedelta(hours=13))
    keys = [*nightly, deploy, rollback]

    assert backup.retention_keys(keys, now=day + timedelta(hours=13)) == set(keys)

    kept_later = backup.retention_keys(keys, now=day + timedelta(days=4))
    assert rollback in kept_later
    assert deploy not in kept_later


def test_retention_keeps_or_prunes_both_parts_of_a_backup():
    now = datetime(2026, 8, 8, 2, tzinfo=timezone.utc)
    dumps = [_name(now - timedelta(days=day)) for day in range(400)]
    archives = [backup._files_key(key) for key in dumps]

    kept = backup.retention_keys([*archives, *dumps], now=now)

    kept_dumps = backup.retention_keys(dumps, now=now)
    assert kept == kept_dumps | {backup._files_key(key) for key in kept_dumps}


@pytest.mark.parametrize("age", [timedelta(days=4), timedelta(days=25), timedelta(days=200)])
def test_retention_prefers_a_complete_backup_to_a_later_dump_without_files(age):
    failed = datetime(2026, 7, 31, 10, tzinfo=timezone.utc)  # the last run of its week and month
    complete = _name(failed - timedelta(hours=8))
    archive = backup._files_key(complete)
    # A prune by an older release leaves the archive of the dump it removed.
    orphan = backup._files_key(_name(failed - timedelta(days=1)))
    later = [_name(failed + timedelta(days=day)) for day in range(1, age.days + 1)]
    keys = [complete, archive, _name(failed), orphan, *later, *map(backup._files_key, later)]

    kept = backup.retention_keys(keys, now=failed + age)

    assert {complete, archive} <= kept
    assert not {_name(failed), orphan} & kept
    assert _name(failed) in backup.retention_keys(keys, now=failed + timedelta(days=2))


def test_backup_restores_the_database_and_every_file_on_a_new_host(new_host):
    key = backup.restore(None, None, allow_production=True)
    backup.restore_files(None)

    assert new_host.restored == ("metaharmonizer", b"dump")
    assert _files(backup.DATA_DIR) == FILES
    assert set(new_host.bucket.objects) == {key, backup._files_key(key)}


def test_a_study_added_during_the_dump_has_its_file_in_the_backup(host, tmp_path, monkeypatch):
    def dump(_database, path):
        path.write_bytes(b"dump")
        (backup.DATA_DIR / "uploads" / "added.csv").write_bytes(b"added")

    monkeypatch.setattr(backup, "_dump_database", dump)
    backup.backup()
    monkeypatch.setattr(backup, "DATA_DIR", _data_dir(tmp_path / "new-host", {}))

    backup.restore_files(None)

    assert _files(backup.DATA_DIR)["uploads/added.csv"] == b"added"


def test_a_hard_linked_file_is_restored(host, tmp_path, monkeypatch):
    uploads = backup.DATA_DIR / "uploads"
    os.link(uploads / "cohort_1a2b3c4d.csv", uploads / "linked.csv")
    backup.backup()
    monkeypatch.setattr(backup, "DATA_DIR", _data_dir(tmp_path / "new-host", {}))

    backup.restore_files(None)

    assert _files(backup.DATA_DIR) == FILES | {"uploads/linked.csv": FILES["uploads/cohort_1a2b3c4d.csv"]}


@pytest.mark.parametrize("fault", [FileNotFoundError, PermissionError, ConnectionError])
def test_a_failed_files_part_fails_the_run_and_prunes_nothing(host, monkeypatch, fault):
    stale = [_name(datetime(2020, 1, 1, hour, tzinfo=timezone.utc)) for hour in (1, 2)]
    host.bucket.objects.update({key: (OLD_BACKUP, OLD_METADATA) for key in stale})
    upload = host.bucket.upload_file

    def unreadable(*_args, **_options):
        raise PermissionError

    def refuse_archives(path, bucket, key, ExtraArgs):
        if key.endswith(".files.tar.gz.enc"):
            raise ConnectionError
        upload(path, bucket, key, ExtraArgs)

    with monkeypatch.context() as patch, pytest.raises(fault):
        if fault is FileNotFoundError:
            patch.setattr(backup, "FILE_STORES", (*backup.FILE_STORES, "missing"))
        elif fault is PermissionError:
            patch.setattr(tarfile.TarFile, "add", unreadable)
        else:
            patch.setattr(host.bucket, "upload_file", refuse_archives)
        backup.backup()

    (new_key,) = host.bucket.objects.keys() - set(stale)
    assert new_key.endswith(".dump.enc")
    assert host.bucket.objects.keys() == {*stale, new_key}

    backup.backup()
    assert stale[0] not in host.bucket.objects


def test_an_earlier_backup_can_be_chosen(host, tmp_path, monkeypatch):
    newest = backup.backup()
    earlier = _name(datetime(2026, 8, 17, tzinfo=timezone.utc))
    for part in (str, backup._files_key):
        host.bucket.objects[part(earlier)] = host.bucket.objects.pop(part(newest))
    monkeypatch.setattr(backup, "_dump_database", lambda _db, path: path.write_bytes(b"later"))
    (backup.DATA_DIR / "uploads" / "later.csv").write_bytes(b"later")
    backup.backup()
    monkeypatch.setattr(backup, "DATA_DIR", _data_dir(tmp_path / "new-host", {}))

    backup.restore(None, earlier, allow_production=True)
    backup.restore_files(earlier)

    assert host.restored == ("metaharmonizer", b"dump")
    assert _files(backup.DATA_DIR) == FILES


def test_a_file_deleted_during_the_backup_is_left_out(host, tmp_path, monkeypatch):
    listed = [backup.DATA_DIR / "uploads" / "deleted.csv", *backup._stored_files()]
    monkeypatch.setattr(backup, "_stored_files", lambda: iter(listed))

    assert backup.archive_files(tmp_path / "files.tar.gz") == len(FILES)


def test_objects_the_storage_refuses_to_delete_are_reported(host, monkeypatch, capsys):
    stale = [_name(datetime(2020, 1, 1, hour, tzinfo=timezone.utc)) for hour in (1, 2, 3)]
    host.bucket.objects.update({key: (OLD_BACKUP, OLD_METADATA) for key in stale})
    refused = {"Errors": [{"Key": stale[0], "Message": "Access Denied"}]}
    monkeypatch.setattr(host.bucket, "delete_objects", lambda **_: refused)

    backup.backup()

    output = capsys.readouterr()
    assert f"could not prune {stale[0]}: Access Denied" in output.err
    assert "pruned=1" in output.out


def test_another_key_is_refused_before_anything_is_downloaded(new_host, tmp_path, monkeypatch):
    other = backup.generate_key(tmp_path / "other.key")
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY_FILE", str(tmp_path / "other.key"))
    monkeypatch.delattr(_Bucket, "download_file")
    expected = f"needs the key with fingerprint {new_host.fingerprint}; this key's is {other}"

    with pytest.raises(RuntimeError, match=expected):
        backup.restore(None, None, allow_production=True)
    with pytest.raises(RuntimeError, match=expected):
        backup.restore_files(None)


def test_a_damaged_files_archive_restores_nothing(new_host):
    (key,) = [key for key in new_host.bucket.objects if key.endswith(".files.tar.gz.enc")]
    content, metadata = new_host.bucket.objects[key]
    new_host.bucket.objects[key] = (content[:-1] + bytes([content[-1] ^ 1]), metadata)

    with pytest.raises(RuntimeError, match="damaged"):
        backup.restore_files(None)

    assert _files(backup.DATA_DIR) == {}


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("../evil", tarfile.REGTYPE),
        ("/evil", tarfile.REGTYPE),
        ("corpus/evil", tarfile.REGTYPE),
        ("uploads/../../evil", tarfile.REGTYPE),
        ("uploads/../../backup.key", tarfile.REGTYPE),  # exists
        ("uploads/../schema/evil", tarfile.REGTYPE),
        ("uploads/evil", tarfile.SYMTYPE),
        ("uploads/evil", tarfile.LNKTYPE),
    ],
)
def test_an_archive_cannot_write_outside_the_stores(host, tmp_path, name, kind):
    source = tmp_path / "files.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        entry = tarfile.TarInfo(name)
        entry.type, entry.linkname = kind, "/etc/passwd"
        archive.addfile(entry)

    with pytest.raises((RuntimeError, tarfile.OutsideDestinationError)):
        backup.extract_files(source)

    assert not list(tmp_path.rglob("evil*"))


def test_restoring_files_again_finishes_the_job_without_replacing_any(new_host, monkeypatch):
    aliases = backup.DATA_DIR / "schema" / "aliases" / "current.alias.csv"
    aliases.write_bytes(b"edited since")
    extract = tarfile.TarFile.extract

    def interrupted(archive, member, folder, **options):
        extract(archive, member, folder, **options)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(tarfile.TarFile, "extract", interrupted)
        backup.restore_files(None)
    assert not set(_files(backup.DATA_DIR)) & (FILES.keys() - {"schema/aliases/current.alias.csv"})

    backup.restore_files(None)

    assert _files(backup.DATA_DIR) == FILES | {"schema/aliases/current.alias.csv": b"edited since"}


def test_a_restored_alias_dictionary_is_newer_than_the_cache_it_replaces(new_host):
    cache = backup.DATA_DIR / "schema" / "aliases" / "merged.cmd.alias.csv"
    cache.write_bytes(b"built from a wrong dictionary")

    backup.restore_files(None)

    restored = cache.with_name("current.alias.csv")
    assert restored.stat().st_mtime_ns > cache.stat().st_mtime_ns


def test_a_backup_made_before_files_were_included_still_restores(host, tmp_path, monkeypatch, capsys):
    old_key = _name(datetime(2026, 8, 17, tzinfo=timezone.utc))
    host.bucket.objects[old_key] = (OLD_BACKUP, OLD_METADATA)
    (tmp_path / "old.key").write_text(bytes(range(32)).hex())
    (tmp_path / "old.key").chmod(0o600)
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY_FILE", str(tmp_path / "old.key"))

    backup.restore(None, None, allow_production=False, target_database_name="scratch")
    assert host.restored == ("scratch", b"database")
    with pytest.raises(RuntimeError, match="holds only the database"):
        backup.restore_files(None)

    new_key = backup.backup()
    capsys.readouterr()
    backup.list_backups()
    assert capsys.readouterr().out.splitlines() == [
        # The start of the key's SHA-256, as docs/host-recovery.md computes it.
        f"{new_key} files=yes key=630dcd2966c43366",
        f"{old_key} files=no key=not-recorded",
    ]


def test_a_lookup_that_finds_no_backup_says_where_it_looked(host):
    with pytest.raises(RuntimeError, match="no backups found in s3://backups/postgres/metaharmonizer/"):
        backup.list_backups()


def test_backup_covers_every_folder_the_app_stores_files_in():
    from app.core.storage import LocalStorage
    from app.routers import admin

    assert {backup.DATA_DIR / store for store in backup.FILE_STORES} == {
        LocalStorage().base,
        admin.SCHEMA_STORE,
        admin.ALIAS_STORE,
    }


async def test_verify_names_every_missing_file_the_database_refers_to(
    database_url, tmp_path, monkeypatch, capsys
):
    from app.core import storage
    from app.db import session
    from app.db.models import SchemaVersion, Study

    engine = create_async_engine(database_url, poolclass=sa.pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(sa.text("SELECT 1"))
    except Exception:
        pytest.skip("dev Postgres not reachable")
    monkeypatch.setattr(session, "SessionLocal", async_sessionmaker(engine))
    monkeypatch.setattr(storage, "get_storage", lambda: storage.LocalStorage(tmp_path))
    schema = tmp_path / "schema.csv"
    (tmp_path / "kept.csv").touch()
    async with session.SessionLocal() as db:
        db.add_all(
            [
                Study(id="kept", name="kept", file_path="kept.csv"),
                Study(id="lost", name="lost", file_path="lost.csv"),
                Study(id="never", name="never", file_path="never-stored.csv", status="failed"),
                SchemaVersion(target_schema="cmd", label="v2", source_path=str(schema)),
            ]
        )
        await db.commit()

    assert not await backup.verify()
    lines = capsys.readouterr().out.splitlines()
    assert "studies: 3" in lines
    assert lines[-3:] == ["missing file: lost.csv", f"missing file: {schema}", "missing files: 2"]

    (tmp_path / "lost.csv").touch()
    schema.touch()
    assert await backup.verify()


def test_restore_refuses_production_database(monkeypatch):
    url = "postgresql+asyncpg://mh:secret@postgres:5432/metaharmonizer"
    monkeypatch.setenv("DATABASE_URL", url)

    for target in (url, None):
        with pytest.raises(RuntimeError, match="refusing"):
            backup.restore(target, "postgres/example.dump.enc", allow_production=False)


def test_roundtrip_requires_separate_scratch_database(monkeypatch):
    url = "postgresql+asyncpg://" + "mh:pw@" + "postgres:5432/metaharmonizer"
    monkeypatch.setenv("DATABASE_URL", url)

    with pytest.raises(RuntimeError, match="separate scratch database"):
        backup.roundtrip(target_database_url=url)


def test_roundtrip_derives_scratch_url_without_repeating_credentials(monkeypatch):
    source = "postgresql+asyncpg://" + "mh:pw@" + "postgres:5432/metaharmonizer"
    monkeypatch.setenv("DATABASE_URL", source)
    seen = {}

    def capture(_dump, target, _temp):
        seen["target"] = target

    monkeypatch.setattr(backup, "_dump_database", lambda _source, destination: destination.write_bytes(b"dump"))
    monkeypatch.setattr(backup, "encrypt_file", lambda source, destination, _key: destination.write_bytes(source.read_bytes()) or "hash")
    monkeypatch.setattr(backup, "decrypt_file", lambda source, destination, _key: destination.write_bytes(source.read_bytes()))
    monkeypatch.setattr(backup, "_restore_dump", capture)
    monkeypatch.setattr(backup, "_load_key", lambda _path: bytes(32))

    backup.roundtrip(target_database_name="metaharmonizer_restore_ci")

    assert seen["target"].database == "metaharmonizer_restore_ci"
    assert seen["target"].username == "mh"
    assert seen["target"].password == "pw"