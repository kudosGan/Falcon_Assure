"""One organization must never read or change another's records."""
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.db import T, engine, tenant


@pytest.fixture
def victim(org):
    system = org.system("Secret reactor controls")
    a = org.assessments(system["id"])[0]
    evidence = org.admin.ok("POST", f"/api/assessments/{a['id']}/evidence",
                            files={"file": ("secret.txt", b"reactor passphrase rotation record")})
    risk = org.admin.ok("POST", "/api/risks", json={
        "title": "Secret reactor risk", "system_id": system["id"], "likelihood": 3, "impact": 3,
        "residual_likelihood": 3, "residual_impact": 3})
    plan = org.admin.ok("POST", "/api/plans", json={"name": "Secret plan", "system_id": system["id"]})
    task = org.admin.ok("POST", f"/api/plans/{plan['id']}/tasks", json={
        "title": "Secret task", "start_date": "2026-01-01", "due_date": "2026-02-01"})
    policy = org.admin.ok("POST", "/api/policies", json={"name": "Secret reactor policy", "body": "secret"})
    return dict(org=org, system=system["id"], assessment=a["id"], evidence=evidence["id"], risk=risk["id"],
                plan=plan["id"], task=task["id"], policy=policy["id"], user=org.me["id"])


def test_cannot_read_other_organization(victim, other):
    for path in ("/api/systems/{system}", "/api/systems/{system}/assessments", "/api/assessments/{assessment}",
                 "/api/evidence/{evidence}/download", "/api/plans/{plan}", "/api/policies/{policy}",
                 "/api/users/{user}", "/api/systems/{system}/report.pdf", "/api/systems/{system}/ssp.pdf",
                 "/api/systems/{system}/poam.csv"):
        response = other.admin.get(path.format(**victim))
        assert response.status_code == 404, f"{path} returned {response.status_code}"


def test_cannot_change_other_organization(victim, other):
    risk = {"title": "x", "likelihood": 1, "impact": 1, "residual_likelihood": 1, "residual_impact": 1}
    task = {"title": "x", "start_date": "2026-01-01", "due_date": "2026-01-02"}
    attempts = [
        ("PATCH", "/api/systems/{system}", {"name": "owned"}), ("DELETE", "/api/systems/{system}", None),
        ("PATCH", "/api/assessments/{assessment}", {"statement": "owned"}),
        ("POST", "/api/assessments/{assessment}/comments", {"body": "hi"}),
        ("DELETE", "/api/evidence/{evidence}", None), ("PUT", "/api/risks/{risk}", risk),
        ("DELETE", "/api/risks/{risk}", None), ("DELETE", "/api/plans/{plan}", None),
        ("PUT", "/api/tasks/{task}", task), ("PATCH", "/api/policies/{policy}", {"name": "owned"}),
        ("PATCH", "/api/users/{user}", {"active": False}),
    ]
    for method, path, body in attempts:
        response = other.admin.request(method, path.format(**victim), json=body)
        assert response.status_code == 404, f"{method} {path} returned {response.status_code}"
    assert victim["org"].admin.ok("GET", f"/api/systems/{victim['system']}")["name"] == "Secret reactor controls"


def test_cannot_link_to_other_organization_records(victim, other):
    """Referencing a foreign id in your own record is refused too."""
    mine = other.system("Mine")
    bad = [
        ("POST", "/api/risks", {"title": "x", "system_id": victim["system"], "likelihood": 1, "impact": 1,
                                "residual_likelihood": 1, "residual_impact": 1}),
        ("POST", "/api/plans", {"name": "x", "owner_id": victim["user"]}),
        ("POST", f"/api/systems/{mine['id']}/inherit", {"service_id": victim["system"]}),
    ]
    for method, path, body in bad:
        assert other.admin.request(method, path, json=body).status_code == 404, path


def test_lists_exports_search_and_ai_stay_inside_the_tenant(victim, other):
    other.system("Mine")
    for path in ("/api/systems", "/api/risks", "/api/plans", "/api/policies", "/api/users", "/api/audit",
                 "/api/dashboard", "/api/risk-dashboard", "/api/export/systems.csv",
                 "/api/export/assessments.csv", "/api/export/risks.csv", "/api/export/tasks.csv",
                 "/api/search?q=secret reactor passphrase", "/api/ai/drafts"):
        response = other.admin.get(path)
        assert response.status_code == 200, f"{path} {response.text}"
        assert "secret" not in response.text.lower(), f"{path} leaked data"
    draft = other.admin.ok("POST", "/api/ai/chat", json={"question": "secret reactor passphrase rotation"})
    assert "secret reactor" not in str(draft["output"]).lower() and "passphrase" not in str(draft["output"])
    # The owner does find it, so the searches above were meaningful.
    assert "reactor" in victim["org"].admin.get("/api/search?q=secret reactor").text.lower()


def test_database_enforces_isolation_without_the_api(victim, other):
    with tenant(other.me["organization"]["id"]) as conn:
        assert conn.execute(select(T.systems.c.id).where(T.systems.c.id == victim["system"])).first() is None
        changed = conn.execute(T.systems.update().where(T.systems.c.id == victim["system"]).values(name="x"))
        assert changed.rowcount == 0
    with tenant(None) as conn:  # no tenant set: nothing is visible
        for table in (T.systems, T.users, T.evidence, T.audit_log):
            assert conn.execute(select(table).limit(1)).first() is None
    with pytest.raises(DBAPIError):  # cannot insert into another tenant
        with tenant(other.me["organization"]["id"]) as conn:
            conn.execute(T.systems.insert().values(org_id=victim["org"].me["organization"]["id"], name="x",
                                                   framework_id=other.framework_id))


def test_app_role_is_not_privileged():
    with engine.connect() as conn:
        role = conn.execute(text("SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles "
                                 "WHERE rolname = current_user")).one()
        owned = conn.execute(text("SELECT count(*) FROM pg_tables WHERE tableowner = current_user")).scalar()
    assert not any(role) and owned == 0


def test_audit_log_is_append_only(org):
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(DBAPIError):
            with tenant(org.me["organization"]["id"]) as conn:
                conn.execute(text(statement))


def test_platform_admin_sees_organizations_but_no_compliance_data(victim):
    from sqlalchemy import create_engine
    from app import security
    from app.config import settings
    from .conftest import PASSWORD, new_client
    owner = create_engine(settings.owner_database_url)
    with owner.begin() as conn:
        if not conn.execute(select(T.users).where(T.users.c.is_platform_admin)).first():
            conn.execute(T.users.insert().values(email="platform@example.com", name="P", is_platform_admin=True,
                                                 password_hash=security.hash_password(PASSWORD)))
    client = new_client()
    client.authorize(client.post("/api/auth/login",
                                 json={"email": "platform@example.com", "password": PASSWORD}))
    orgs = client.ok("GET", "/api/platform/organizations")
    assert orgs and set(orgs[0]) == {"id", "name", "slug", "status", "plan", "users", "created_at"}
    for path in ("/api/systems", "/api/risks", f"/api/assessments/{victim['assessment']}", "/api/audit"):
        assert client.get(path).status_code == 403
    assert victim["org"].admin.get("/api/platform/organizations").status_code == 403
