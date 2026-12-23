"""Tests run against a freshly migrated throwaway database (falcon_test)."""
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.update(DB_NAME="falcon_test", DEMO_MODE="true", DEPLOYMENT_MODE="multi", ANTHROPIC_API_KEY="",
                  SMTP_HOST="", UPLOAD_DIR=tempfile.mkdtemp(prefix="falcon-test-"))

import psycopg  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402

PASSWORD = "Test-Password-123!"


@pytest.fixture(scope="session", autouse=True)
def database():
    server = dict(host=settings.db_host, port=settings.db_port, user="falcon_owner",
                  password=settings.owner_db_password, dbname="postgres", autocommit=True)
    with psycopg.connect(**server) as conn:
        conn.execute("DROP DATABASE IF EXISTS falcon_test WITH (FORCE)")
        conn.execute("CREATE DATABASE falcon_test")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True)

    # A small invented framework, so tests do not depend on a download.
    from sqlalchemy import create_engine
    from app.catalog import add_baseline, import_cpcsc, insert_framework
    from app.db import T
    owner = create_engine(settings.owner_database_url)
    T.frameworks
    with owner.begin() as conn:
        fid = insert_framework(conn, dict(key="test", name="Test Framework", version="1"), [
            {"control_id": f"TC-{i}", "title": f"Test control {i}", "statement": f"Do thing {i}."}
            for i in range(1, 5)])
        from sqlalchemy import select
        pks = [r[0] for r in conn.execute(select(T.controls.c.id).where(T.controls.c.framework_id == fid))]
        add_baseline(conn, fid, "All", pks)
        import_cpcsc(conn)
    owner.dispose()


class Client(TestClient):
    """Signed-in API client that sends the CSRF header like the web app does."""

    def authorize(self, response):
        assert response.status_code in (200, 201), response.text
        self.headers["x-csrf-token"] = response.json()["csrf_token"]
        return self

    def ok(self, method: str, path: str, **kwargs):
        response = self.request(method, path, **kwargs)
        assert response.status_code < 300, f"{method} {path}: {response.status_code} {response.text}"
        return response.json() if response.content and "json" in response.headers.get("content-type", "") else response


def new_client() -> Client:
    from app.main import app
    from app.routers.accounts import login_limiter
    login_limiter.hits.clear()
    return Client(app)


class Org:
    def __init__(self):
        tag = uuid.uuid4().hex[:8]
        self.admin = new_client()
        self.email = f"admin-{tag}@example.com"
        self.admin.authorize(self.admin.post("/api/auth/signup", json={
            "organization": f"Org {tag}", "name": "Admin", "email": self.email, "password": PASSWORD}))
        self.me = self.admin.ok("GET", "/api/me")
        self.roles = {r["name"]: r["id"] for r in self.admin.ok("GET", "/api/roles")}
        framework = next(f for f in self.admin.ok("GET", "/api/frameworks") if f["key"] == "test")
        self.framework_id, self.baseline_id = framework["id"], framework["baselines"][0]["id"]

    def user(self, role: str, attributes=()):
        email = f"{uuid.uuid4().hex[:8]}@example.com"
        record = self.admin.ok("POST", "/api/users", json={
            "name": role, "email": email, "role_id": self.roles[role], "password": PASSWORD,
            "attributes": list(attributes)})
        client = new_client()
        client.authorize(client.post("/api/auth/login", json={"email": email, "password": PASSWORD}))
        client.user_id, client.email = record["id"], email
        return client

    def system(self, name="System", **extra):
        return self.admin.ok("POST", "/api/systems", json={
            "name": name, "framework_id": self.framework_id, "baseline_id": self.baseline_id,
            "owner_id": self.me["id"], "scope": "Everything", **extra})

    def assessments(self, system_id):
        return self.admin.ok("GET", f"/api/systems/{system_id}/assessments")


@pytest.fixture
def org():
    return Org()


@pytest.fixture
def other():
    return Org()
