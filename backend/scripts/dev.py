"""Local development without Docker, using the PostgreSQL bundled with pixeltable-pgserver.

    python scripts/dev.py db      start PostgreSQL on port 5432 (creates .env on first run)
    python scripts/dev.py setup   db + migrate + import NIST 800-53 + demo seed
    python scripts/dev.py stop    stop PostgreSQL
"""
import secrets
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
DATA = ROOT / ".devdata" / "pg"
sys.path.insert(0, str(BACKEND))


def ensure_env():
    env = ROOT / ".env"
    if not env.exists():
        env.write_text(f"OWNER_DB_PASSWORD={secrets.token_urlsafe(24)}\n"
                       f"APP_DB_PASSWORD={secrets.token_urlsafe(24)}\n"
                       "DEPLOYMENT_MODE=multi\nDEMO_MODE=true\nANTHROPIC_API_KEY=\n")


def pg(tool: str) -> str:
    import pixeltable_pgserver
    return str(Path(pixeltable_pgserver.__file__).parent / "pginstall" / "bin" / tool)


def run(*args, check=True, **kw):
    return subprocess.run(args, check=check, **kw)


def start_db():
    ensure_env()
    from app.config import settings
    if not (DATA / "PG_VERSION").exists():
        DATA.mkdir(parents=True, exist_ok=True)
        pwfile = DATA.parent / "pw"
        pwfile.write_text(settings.owner_db_password)
        run(pg("initdb"), "-D", str(DATA), "-U", "falcon_owner", "-E", "UTF8", "--locale=C",
            "--auth=scram-sha-256", f"--pwfile={pwfile}")
        pwfile.unlink()
    if run(pg("pg_ctl"), "-D", str(DATA), "status", check=False, capture_output=True).returncode:
        run(pg("pg_ctl"), "-D", str(DATA), "-l", str(DATA.parent / "postgres.log"),
            "-o", f"-p {settings.db_port} -c listen_addresses=127.0.0.1", "-w", "start",
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    create_database(settings.db_name)
    print(f"PostgreSQL ready on 127.0.0.1:{settings.db_port}")


def create_database(name: str):
    import psycopg
    from app.config import settings
    with psycopg.connect(host=settings.db_host, port=settings.db_port, user="falcon_owner",
                         password=settings.owner_db_password, dbname="postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            c.execute(f'CREATE DATABASE "{name}"')


def python(*args):
    run(sys.executable, *args, cwd=BACKEND)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "db"
    if command == "stop":
        run(pg("pg_ctl"), "-D", str(DATA), "stop")
    else:
        start_db()
        if command == "setup":
            python("-m", "alembic", "upgrade", "head")
            python("-m", "app.catalog")
            python("-m", "app.seed")
