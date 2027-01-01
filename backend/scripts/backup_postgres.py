"""Encrypted backup and restore of the database and the files it refers to.

A backup is two objects with the same timestamp in an S3-compatible bucket such
as Cloudflare R2: a PostgreSQL dump, and an archive of the uploads, the
admin-uploaded schema versions and the alias dictionary.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hashlib
import os
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

import boto3
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy.engine import URL, make_url

MAGIC = b"MHBK1\0"
NONCE_SIZE = 12
TAG_SIZE = 16
CHUNK_SIZE = 1024 * 1024
DUMP_SUFFIX = ".dump.enc"
FILES_SUFFIX = ".files.tar.gz.enc"
TIMESTAMP_RE = re.compile(r"-(\d{8}T\d{6}Z)\.(?:dump|files\.tar\.gz)\.enc$")
FINGERPRINT_FIELD = "key-fingerprint"
# Every backup this recent is kept, so a backup taken by a same-day rollback
# never prunes the one its deployment took before changing anything.
KEEP_ALL_WITHIN = timedelta(hours=72)
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
# The folders of DATA_DIR that cannot be rebuilt. The API mounts a volume on each.
FILE_STORES = ("uploads", "schema/versions", "schema/aliases")
# Left out of a backup: the marker Compose puts in every volume, and caches that
# the app builds from the other files.
NOT_ARCHIVED = (".initialized", "schema/versions/.compiled/*", "schema/aliases/merged*.alias.csv")


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def _database_url(value: str | None = None) -> URL:
    raw = value or _required_env("DATABASE_URL")
    return make_url(raw.replace("postgresql+asyncpg://", "postgresql://", 1))


def _target_database(source: URL, url: str | None, name: str | None) -> URL:
    """The database to restore into: a full URL, another name on the configured
    server, which keeps its password out of the arguments, or the configured one."""
    if url and name:
        raise RuntimeError("set only one of target_database_url and target_database_name")
    if url:
        return _database_url(url)
    return source.set(database=name) if name else source


def _safe_name(database: URL) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", database.database or "postgres")


def _database_prefix(database: URL) -> str:
    prefix = os.getenv("BACKUP_PREFIX", "postgres/").strip("/") + "/"
    return f"{prefix}{_safe_name(database)}/"


def _postgres_env(url: URL) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PGHOST": url.host or "localhost",
            "PGPORT": str(url.port or 5432),
            "PGUSER": url.username or "postgres",
            "PGDATABASE": url.database or "postgres",
        }
    )
    if url.password:
        env["PGPASSWORD"] = url.password
    return env


def _load_key(path: Path) -> bytes:
    if not path.is_file():
        raise RuntimeError(f"backup encryption key not found: {path}")
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise RuntimeError(f"backup encryption key must not be group/world accessible: {path}")
    encoded = path.read_text(encoding="ascii").strip()
    try:
        key = bytes.fromhex(encoded) if len(encoded) == 64 else base64.urlsafe_b64decode(encoded)
    except (ValueError, binascii.Error) as exc:
        raise RuntimeError("backup encryption key is not valid hex/base64") from exc
    if len(key) != 32:
        raise RuntimeError("backup encryption key must decode to exactly 32 bytes")
    return key


def _configured_key() -> bytes:
    return _load_key(
        Path(os.getenv("BACKUP_ENCRYPTION_KEY_FILE", "/run/secrets/metaharmonizer-backup.key"))
    )


def key_fingerprint(key: bytes) -> str:
    """Tells keys apart without revealing them: the start of the key's SHA-256."""
    return hashlib.sha256(key).hexdigest()[:16]


def generate_key(path: Path) -> str:
    """Write a new key to ``path``, which must not exist; returns its fingerprint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(base64.urlsafe_b64encode(key).decode("ascii") + "\n")
    return key_fingerprint(key)


def encrypt_file(source: Path, destination: Path, key: bytes) -> str:
    nonce = secrets.token_bytes(NONCE_SIZE)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(MAGIC)
    digest = hashlib.sha256()
    with source.open("rb") as src, destination.open("wb") as dst:
        header = MAGIC + nonce
        dst.write(header)
        digest.update(header)
        while chunk := src.read(CHUNK_SIZE):
            encrypted = encryptor.update(chunk)
            dst.write(encrypted)
            digest.update(encrypted)
        final = encryptor.finalize()
        dst.write(final)
        digest.update(final)
        dst.write(encryptor.tag)
        digest.update(encryptor.tag)
    return digest.hexdigest()


def decrypt_file(source: Path, destination: Path, key: bytes) -> None:
    total_size = source.stat().st_size
    header_size = len(MAGIC) + NONCE_SIZE
    if total_size <= header_size + TAG_SIZE:
        raise RuntimeError("encrypted backup is truncated")
    with source.open("rb") as src:
        magic = src.read(len(MAGIC))
        if magic != MAGIC:
            raise RuntimeError("encrypted backup has an unknown format")
        nonce = src.read(NONCE_SIZE)
        src.seek(-TAG_SIZE, os.SEEK_END)
        tag = src.read(TAG_SIZE)
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(MAGIC)
        remaining = total_size - header_size - TAG_SIZE
        src.seek(header_size)
        with destination.open("wb") as dst:
            while remaining:
                chunk = src.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    raise RuntimeError("encrypted backup is truncated")
                remaining -= len(chunk)
                dst.write(decryptor.update(chunk))
            try:
                dst.write(decryptor.finalize())
            except InvalidTag as exc:
                raise RuntimeError(
                    "the key does not fit this backup, or the backup is damaged"
                ) from exc


def _stored_files() -> Iterator[Path]:
    def fail(error: OSError) -> None:
        raise error

    for store in FILE_STORES:
        # Without onerror, os.walk skips a folder that is missing or unreadable.
        for folder, _, names in os.walk(DATA_DIR / store, onerror=fail):
            for path in (Path(folder) / name for name in names):
                if not any(path.match(pattern) for pattern in NOT_ARCHIVED):
                    yield path


def archive_files(destination: Path) -> int:
    """Archive every stored file; returns how many."""
    count = 0
    # dereference stores a linked file's content: a restore refuses links.
    with tarfile.open(destination, "w:gz", compresslevel=6, dereference=True) as archive:
        for path in _stored_files():
            try:
                archive.add(path, path.relative_to(DATA_DIR).as_posix(), recursive=False)
            except FileNotFoundError:
                continue  # deleted with its study since the folder was listed
            count += 1
    return count


def extract_files(source: Path) -> tuple[int, int]:
    """Put archived files back in their folders, never replacing one that is
    there; returns how many were restored and how many were already there."""
    restored = kept = 0
    with tarfile.open(source, "r:gz") as archive:
        for member in archive:
            store = next((s for s in FILE_STORES if member.name.startswith(f"{s}/")), None)
            if store is None or not member.isreg():
                raise RuntimeError(f"unexpected entry in the files archive: {member.name}")
            folder = DATA_DIR / store
            name = member.name.removeprefix(f"{store}/")
            # Refuses a path that leads out of the folder.
            member = tarfile.data_filter(member.replace(name=name, deep=False), str(folder))
            target = folder / member.name
            if target.exists():
                kept += 1
                continue
            # Renamed once complete, so that a rerun after an interrupted
            # restore doesn't keep half a file.
            partial = member.replace(name=f"{member.name}.restoring", deep=False)
            # Without its old modification time: the app rebuilds its alias cache
            # only from a dictionary that is newer than the cache.
            archive.extract(partial, folder, set_attrs=False, filter="data")
            os.replace(folder / partial.name, target)
            restored += 1
    return restored, kept


def _file_sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.digest()


def _timestamp_from_key(key: str) -> datetime | None:
    match = TIMESTAMP_RE.search(key)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _files_key(object_key: str) -> str:
    """The files archive of the backup that ``object_key`` belongs to."""
    return object_key.removesuffix(DUMP_SUFFIX).removesuffix(FILES_SUFFIX) + FILES_SUFFIX


def retention_keys(keys: list[str], now: datetime | None = None) -> set[str]:
    """The keys to keep. A backup's dump and files archive share a timestamp, so
    they are kept or pruned together."""
    stamps = {key: stamp for key in keys if (stamp := _timestamp_from_key(key))}
    dumps = {stamp for key, stamp in stamps.items() if key.endswith(DUMP_SUFFIX)}
    complete = dumps & {stamp for key, stamp in stamps.items() if key.endswith(FILES_SUFFIX)}
    cutoff = (now or datetime.now(timezone.utc)) - KEEP_ALL_WITHIN
    keep = {stamp for stamp in stamps.values() if stamp >= cutoff}
    buckets: tuple[tuple[int, Callable[[datetime], object]], ...] = (
        (7, lambda stamp: stamp.date()),
        (4, lambda stamp: stamp.isocalendar()[:2]),
        (12, lambda stamp: (stamp.year, stamp.month)),
    )
    for limit, bucket_of in buckets:
        points: dict[object, datetime] = {}
        for stamp in sorted(dumps, reverse=True):
            bucket = bucket_of(stamp)
            # The newest, unless it lacks the files that an earlier one has: a run
            # that failed on them must not displace a complete backup.
            if bucket not in points or (stamp in complete and points[bucket] not in complete):
                points[bucket] = stamp
        keep.update(list(points.values())[:limit])
    return {key for key, stamp in stamps.items() if stamp in keep}


def _r2_client():
    return boto3.client(
        "s3",
        endpoint_url=_required_env("BACKUP_R2_ENDPOINT"),
        aws_access_key_id=_required_env("BACKUP_R2_ACCESS_KEY_ID"),
        aws_secret_access_key=_required_env("BACKUP_R2_SECRET_ACCESS_KEY"),
        region_name="auto",
    )


def _list_keys(client, bucket: str, prefix: str) -> list[str]:
    keys: list[str] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        keys.extend(item["Key"] for item in page.get("Contents", []))
    return keys


def _prune(client, bucket: str, prefix: str) -> int:
    keys = _list_keys(client, bucket, prefix)
    keep = retention_keys(keys)
    stale = [key for key in keys if _timestamp_from_key(key) and key not in keep]
    removed = len(stale)
    for offset in range(0, len(stale), 1000):
        batch = stale[offset : offset + 1000]
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
        )
        # The next run tries these again.
        for error in response.get("Errors", []):
            removed -= 1
            print(f"could not prune {error['Key']}: {error.get('Message')}", file=sys.stderr)
    return removed


def _encrypt_and_upload(
    client, bucket: str, object_key: str, source: Path, encryption_key: bytes
) -> None:
    """Encrypt and upload ``source``, removing each local copy once it is used."""
    encrypted_path = source.with_name(f"{source.name}.enc")
    sha256 = encrypt_file(source, encrypted_path, encryption_key)
    source.unlink()
    client.upload_file(
        str(encrypted_path),
        bucket,
        object_key,
        ExtraArgs={
            "ContentType": "application/octet-stream",
            "Metadata": {
                "sha256": sha256,
                "encryption": "AES-256-GCM",
                FINGERPRINT_FIELD: key_fingerprint(encryption_key),
            },
        },
    )
    encrypted_path.unlink()


def _recorded_fingerprint(client, bucket: str, object_key: str) -> str | None:
    """The fingerprint of the key that encrypted an object; older backups have none."""
    metadata = client.head_object(Bucket=bucket, Key=object_key)["Metadata"]
    # Some servers and proxies change the case of header names.
    return {name.lower(): value for name, value in metadata.items()}.get(FINGERPRINT_FIELD)


def _download_and_decrypt(
    client, bucket: str, object_key: str, destination: Path, encryption_key: bytes
) -> None:
    """Download and decrypt an object, unless another key encrypted it."""
    recorded = _recorded_fingerprint(client, bucket, object_key)
    fingerprint = key_fingerprint(encryption_key)
    if recorded not in (None, fingerprint):
        raise RuntimeError(
            f"{object_key} needs the key with fingerprint {recorded}; this key's is {fingerprint}"
        )
    encrypted_path = destination.with_name(f"{destination.name}.enc")
    client.download_file(bucket, object_key, str(encrypted_path))
    decrypt_file(encrypted_path, destination, encryption_key)
    encrypted_path.unlink()


def backup() -> str:
    database = _database_url()
    encryption_key = _configured_key()
    bucket = _required_env("BACKUP_R2_BUCKET")
    client = _r2_client()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    database_prefix = _database_prefix(database)
    object_key = f"{database_prefix}{_safe_name(database)}-{stamp}{DUMP_SUFFIX}"
    files_key = _files_key(object_key)

    with tempfile.TemporaryDirectory(prefix="mh-backup-") as temp_dir:
        dump_path = Path(temp_dir) / "database.dump"
        _dump_database(database, dump_path)
        _encrypt_and_upload(client, bucket, object_key, dump_path, encryption_key)
        print(f"uploaded s3://{bucket}/{object_key}")
        # The files go after the dump: a study added in between leaves a file no
        # row refers to, never a row whose file is missing.
        archive_path = Path(temp_dir) / "files.tar.gz"
        count = archive_files(archive_path)
        _encrypt_and_upload(client, bucket, files_key, archive_path, encryption_key)
        removed = _prune(client, bucket, database_prefix)
    print(f"uploaded s3://{bucket}/{files_key}; files={count}; pruned={removed}")
    return object_key


def _find_backups(client, bucket: str) -> list[tuple[str, bool]]:
    """Each backup of the configured database, newest first: the key of its dump,
    and whether it has a files archive."""
    database_prefix = _database_prefix(_database_url())
    keys = _list_keys(client, bucket, database_prefix)
    dumps = [key for key in keys if key.endswith(DUMP_SUFFIX) and _timestamp_from_key(key)]
    if not dumps:
        raise RuntimeError(f"no backups found in s3://{bucket}/{database_prefix}")
    dumps.sort(key=_timestamp_from_key, reverse=True)
    return [(key, _files_key(key) in keys) for key in dumps]


def list_backups() -> None:
    """Print each backup, newest first, with the fingerprint of the key it needs."""
    bucket = _required_env("BACKUP_R2_BUCKET")
    client = _r2_client()
    for object_key, has_files in _find_backups(client, bucket):
        fingerprint = _recorded_fingerprint(client, bucket, object_key) or "not-recorded"
        print(f"{object_key} files={'yes' if has_files else 'no'} key={fingerprint}")


def _same_database(first: URL, second: URL) -> bool:
    return (
        first.host or "localhost",
        first.port or 5432,
        first.database,
    ) == (
        second.host or "localhost",
        second.port or 5432,
        second.database,
    )


def _write_compatible_restore_sql(source: Path, destination: Path) -> int:
    """Remove only pg_dump settings unsupported by older target servers."""
    removed = 0
    with source.open("rb") as src, destination.open("wb") as dst:
        for line in src:
            if line.strip() == b"SET transaction_timeout = 0;":
                removed += 1
                continue
            dst.write(line)
    return removed


def _dump_database(database: URL, destination: Path) -> None:
    subprocess.run(
        [
            "pg_dump",
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            "--file",
            str(destination),
        ],
        env=_postgres_env(database),
        check=True,
    )


def _restore_dump(dump_path: Path, target: URL, temp_dir: Path) -> None:
    raw_sql_path = temp_dir / "database.raw.sql"
    restore_sql_path = temp_dir / "database.restore.sql"
    subprocess.run(
        [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            "--file",
            str(raw_sql_path),
            str(dump_path),
        ],
        check=True,
    )
    _write_compatible_restore_sql(raw_sql_path, restore_sql_path)
    subprocess.run(
        [
            "psql",
            "--set",
            "ON_ERROR_STOP=1",
            "--file",
            str(restore_sql_path),
        ],
        env=_postgres_env(target),
        check=True,
    )
    subprocess.run(
        ["psql", "--tuples-only", "--command", "SELECT version_num FROM alembic_version"],
        env=_postgres_env(target),
        check=True,
    )


def restore(
    target_database_url: str | None,
    object_key: str | None,
    allow_production: bool,
    target_database_name: str | None = None,
) -> str:
    """Restore the database of the newest backup, or of ``object_key``."""
    production = _database_url()
    target = _target_database(production, target_database_url, target_database_name)
    if _same_database(production, target) and not allow_production:
        raise RuntimeError("refusing to restore over the configured production database")

    encryption_key = _configured_key()
    bucket = _required_env("BACKUP_R2_BUCKET")
    client = _r2_client()
    if object_key is None:
        object_key, _ = _find_backups(client, bucket)[0]

    with tempfile.TemporaryDirectory(prefix="mh-restore-") as temp_dir:
        temp_path = Path(temp_dir)
        dump_path = temp_path / "database.dump"
        _download_and_decrypt(client, bucket, object_key, dump_path, encryption_key)
        _restore_dump(dump_path, target, temp_path)
    print(f"restored s3://{bucket}/{object_key} into {target.database}")
    return object_key


def restore_files(object_key: str | None) -> str:
    """Restore the files of the newest backup, or of the one ``object_key``
    (either of its two objects) belongs to."""
    encryption_key = _configured_key()
    bucket = _required_env("BACKUP_R2_BUCKET")
    client = _r2_client()
    if object_key is None:
        object_key, _ = _find_backups(client, bucket)[0]
    files_key = _files_key(object_key)
    if files_key not in _list_keys(client, bucket, files_key):
        raise RuntimeError(f"{object_key} has no files archive: it holds only the database")

    with tempfile.TemporaryDirectory(prefix="mh-restore-") as temp_dir:
        archive_path = Path(temp_dir) / "files.tar.gz"
        _download_and_decrypt(client, bucket, files_key, archive_path, encryption_key)
        restored, kept = extract_files(archive_path)
    print(f"restored {restored} files from s3://{bucket}/{files_key}; {kept} were already there")
    return files_key


async def verify() -> bool:
    """Print what the configured database holds and every file it refers to that
    is not stored; returns whether all of them are."""
    from sqlalchemy import func, select

    from app.core.storage import get_storage
    from app.db.models import AuditEvent, Mapping, SchemaVersion, Study, User
    from app.db.session import SessionLocal

    async with SessionLocal() as db:
        for model in (User, Study, Mapping):
            count = await db.scalar(select(func.count()).select_from(model))
            print(f"{model.__tablename__}: {count}")
        print(f"newest event: {await db.scalar(select(func.max(AuditEvent.created_at)))}")
        # An upload that could not be stored or queued leaves a failed study
        # without its file.
        uploads = await db.scalars(
            select(Study.file_path).where(Study.file_path.is_not(None), Study.status != "failed")
        )
        schemas = await db.scalars(
            select(SchemaVersion.source_path).where(SchemaVersion.source_path.is_not(None))
        )
    missing = [key for key in uploads if not get_storage().exists(key)]
    missing += [path for path in schemas if not Path(path).exists()]
    for name in missing:
        print(f"missing file: {name}")
    print(f"missing files: {len(missing)}")
    return not missing


def roundtrip(
    target_database_url: str | None = None,
    target_database_name: str | None = None,
) -> None:
    source = _database_url()
    target = _target_database(source, target_database_url, target_database_name)
    if _same_database(source, target):
        raise RuntimeError("roundtrip target must be a separate scratch database")
    encryption_key = _configured_key()

    with tempfile.TemporaryDirectory(prefix="mh-backup-roundtrip-") as temp_dir:
        temp_path = Path(temp_dir)
        source_dump = temp_path / "source.dump"
        encrypted = temp_path / "source.dump.enc"
        decrypted = temp_path / "decrypted.dump"
        _dump_database(source, source_dump)
        encrypt_file(source_dump, encrypted, encryption_key)
        decrypt_file(encrypted, decrypted, encryption_key)
        if _file_sha256(source_dump) != _file_sha256(decrypted):
            raise RuntimeError("decrypted dump differs from the source dump")
        _restore_dump(decrypted, target, temp_path)
    print(f"encrypted backup roundtrip restored into {target.database}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("keygen", help="create an encryption key")
    keygen.add_argument("--key-file", type=Path, required=True)
    fingerprint = commands.add_parser(
        "fingerprint", help="print a key's fingerprint, which does not reveal the key"
    )
    fingerprint.add_argument("--key-file", type=Path, help="default: the configured key")
    commands.add_parser("backup", help="back up the database and the stored files")
    commands.add_parser("list", help="list the backups, newest first")
    restore_parser = commands.add_parser("restore", help="restore a backup's database")
    restore_target = restore_parser.add_mutually_exclusive_group()
    restore_target.add_argument("--target-database-url", help="default: the configured database")
    restore_target.add_argument("--target-database-name", help="on the configured server")
    restore_parser.add_argument("--object-key", help="default: the newest backup")
    restore_parser.add_argument(
        "--allow-production", action="store_true", help="allow replacing the configured database"
    )
    restore_files_parser = commands.add_parser(
        "restore-files", help="restore a backup's files, keeping those already there"
    )
    restore_files_parser.add_argument("--object-key", help="default: the newest backup")
    commands.add_parser(
        "verify", help="count the database's rows and check that every file they refer to is stored"
    )
    roundtrip_parser = commands.add_parser(
        "roundtrip", help="dump, encrypt, decrypt and restore into a scratch database"
    )
    roundtrip_target = roundtrip_parser.add_mutually_exclusive_group(required=True)
    roundtrip_target.add_argument("--target-database-url")
    roundtrip_target.add_argument("--target-database-name")
    args = parser.parse_args()

    if args.command == "keygen":
        print(f"created {args.key_file} with fingerprint {generate_key(args.key_file)}")
    elif args.command == "fingerprint":
        key = _load_key(args.key_file) if args.key_file else _configured_key()
        print(key_fingerprint(key))
    elif args.command == "backup":
        backup()
    elif args.command == "list":
        list_backups()
    elif args.command == "restore":
        restore(
            args.target_database_url,
            args.object_key,
            args.allow_production,
            args.target_database_name,
        )
    elif args.command == "restore-files":
        restore_files(args.object_key)
    elif args.command == "verify":
        if not asyncio.run(verify()):
            sys.exit(1)
    else:
        roundtrip(args.target_database_url, args.target_database_name)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        sys.exit(f"error: {exc}")
