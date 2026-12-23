"""Back up the database and uploaded files, or restore a database dump.

    python scripts/backup.py                      writes backups/<timestamp>/
    python scripts/backup.py restore <file.dump>  restores into the configured database

Needs pg_dump/pg_restore on PATH, or the bundled development binaries.
"""
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import ROOT, settings  # noqa: E402


def tool(name: str) -> str:
    if found := shutil.which(name):
        return found
    import pixeltable_pgserver
    return str(Path(pixeltable_pgserver.__file__).parent / "pginstall" / "bin" / name)


def run(name: str, *args):
    connection = ["-h", settings.db_host, "-p", str(settings.db_port), "-U", "falcon_owner"]
    subprocess.run([tool(name), *connection, *args], check=True,
                   env=os.environ | {"PGPASSWORD": settings.owner_db_password})


if len(sys.argv) > 2 and sys.argv[1] == "restore":
    run("pg_restore", "--clean", "--if-exists", "-d", settings.db_name, sys.argv[2])
else:
    target = ROOT / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    target.mkdir(parents=True)
    run("pg_dump", "-Fc", "-f", str(target / "database.dump"), settings.db_name)
    if Path(settings.upload_dir).exists():
        shutil.make_archive(str(target / "uploads"), "zip", settings.upload_dir)
    print(f"Backup written to {target}")
