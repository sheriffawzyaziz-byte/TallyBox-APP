import os
import sqlite3
import subprocess
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.db import connections
from django.utils import timezone


def _dump_postgres(connection, target_path):
    params = connection.settings_dict
    env = os.environ.copy()
    if params.get("PASSWORD"):
        env["PGPASSWORD"] = params["PASSWORD"]
    command = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--file", str(target_path),
        "--host", params.get("HOST") or "localhost",
        "--port", str(params.get("PORT") or 5432),
        "--username", params.get("USER") or "postgres",
        params["NAME"],
    ]
    try:
        subprocess.run(
            command, env=env, check=True, capture_output=True, timeout=600
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors="replace")[:500]
        raise RuntimeError(f"pg_dump failed: {detail}") from exc


def _create_backup_archive(
    archive_path,
    *,
    overwrite=False,
    backup_label="System backup",
):
    connection = connections["default"]
    if connection.vendor not in ("sqlite", "postgresql"):
        raise RuntimeError(
            f"{backup_label} supports SQLite and PostgreSQL databases only."
        )

    backup_dir = archive_path.parent
    backup_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=backup_dir) as temp_dir:
        archive_temp = Path(temp_dir) / archive_path.name

        if connection.vendor == "sqlite":
            database_name = "db.sqlite3"
            database_file = Path(temp_dir) / database_name
            target_connection = sqlite3.connect(database_file)
            try:
                connection.ensure_connection()
                connection.connection.backup(target_connection)
            finally:
                target_connection.close()
        else:
            database_name = "db.dump"
            database_file = Path(temp_dir) / database_name
            _dump_postgres(connection, database_file)

        with zipfile.ZipFile(
            archive_temp,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            archive.write(database_file, database_name)
            media_root = Path(settings.MEDIA_ROOT)
            if media_root.is_dir():
                for media_file in media_root.rglob("*"):
                    if media_file.is_file():
                        archive.write(
                            media_file,
                            Path("media") / media_file.relative_to(media_root),
                        )

        if overwrite:
            os.replace(archive_temp, archive_path)
        else:
            if archive_path.exists():
                raise FileExistsError(str(archive_path))
            os.rename(archive_temp, archive_path)

    return archive_path


def create_manual_backup():
    backup_dir = Path(settings.BASE_DIR) / "backups" / "manual"
    timestamp = timezone.localtime().strftime("%Y-%m-%d_%H-%M-%S-%f")
    suffix = 0
    while True:
        suffix_text = f"_{suffix}" if suffix else ""
        archive_path = backup_dir / (
            f"manual_backup_{timestamp}{suffix_text}.zip"
        )
        try:
            return _create_backup_archive(archive_path)
        except FileExistsError:
            suffix += 1


def create_end_of_day_backup(end_of_day):
    backup_dir = Path(settings.BASE_DIR) / "backups" / "end_of_day"
    archive_path = backup_dir / (
        f"end_of_day_{end_of_day.business_date:%Y-%m-%d}_{end_of_day.pk}.zip"
    )
    if archive_path.exists():
        return archive_path

    return _create_backup_archive(
        archive_path,
        overwrite=True,
        backup_label="End-of-day backup",
    )
