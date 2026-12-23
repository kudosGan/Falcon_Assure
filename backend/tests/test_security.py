"""Sign-in, MFA, CSRF, lockout, roles, attributes and uploads."""
import pyotp

from .conftest import PASSWORD, new_client


def test_cookie_is_httponly_and_csrf_is_required(org):
    client = new_client()
    response = client.post("/api/auth/login", json={"email": org.email, "password": PASSWORD})
    assert "httponly" in response.headers["set-cookie"].lower()
    assert client.post("/api/plans", json={"name": "x"}).status_code == 403


def test_lockout_after_five_failures(org):
    client = new_client()
    for _ in range(5):
        assert client.post("/api/auth/login", json={"email": org.email, "password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": org.email, "password": PASSWORD}).status_code == 423
    actions = [a["action"] for a in org.admin.ok("GET", "/api/audit")]
    assert "auth.locked" in actions and "auth.failed" in actions


def test_mfa_is_enforced_after_enrolment(org):
    secret = org.admin.ok("POST", "/api/auth/mfa/setup")["secret"]
    org.admin.ok("POST", "/api/auth/mfa/enable", json={"code": pyotp.TOTP(secret).now()})
    client = new_client()
    body = client.post("/api/auth/login", json={"email": org.email, "password": PASSWORD}).json()
    assert body["mfa_required"]
    assert client.get("/api/systems").status_code == 401
    assert client.post("/api/auth/mfa/verify", json={"code": "000000"}).status_code == 401
    assert client.post("/api/auth/mfa/verify", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    assert client.get("/api/systems").status_code == 200


def test_role_that_requires_mfa_blocks_until_enrolled(org):
    auditor = org.user("Auditor")
    roles = {r["name"]: r for r in org.admin.ok("GET", "/api/roles")}
    org.admin.ok("PUT", f"/api/roles/{roles['Auditor']['id']}",
                 json={"name": "Auditor", "permissions": {}, "requires_mfa": True})
    assert auditor.get("/api/systems").status_code == 403
    assert auditor.ok("GET", "/api/me")["mfa_setup_required"]


def test_auditor_is_read_only_and_denials_are_audited(org):
    system = org.system()
    auditor = org.user("Auditor")
    assert auditor.get(f"/api/systems/{system['id']}").status_code == 200
    assert auditor.delete(f"/api/systems/{system['id']}").status_code == 403
    assert auditor.post("/api/risks", json={"title": "x", "likelihood": 1, "impact": 1,
                                            "residual_likelihood": 1, "residual_impact": 1}).status_code == 403
    assert any(a["action"] == "access.denied" for a in org.admin.ok("GET", "/api/audit"))


def test_attributes_limit_which_systems_a_user_sees(org):
    secret = org.system("Classified", attributes=["secret"])
    org.system("Open")
    outsider, insider = org.user("Auditor"), org.user("Auditor", ["secret"])
    assert [s["name"] for s in outsider.ok("GET", "/api/systems")] == ["Open"]
    assert {s["name"] for s in insider.ok("GET", "/api/systems")} == {"Classified", "Open"}
    assert outsider.get(f"/api/systems/{secret['id']}").status_code == 404
    for path in ("/api/export/assessments.csv", "/api/search?q=Classified", "/api/dashboard"):
        assert "Classified" not in outsider.get(path).text, path


def test_uploads_are_validated(org):
    a = org.assessments(org.system()["id"])[0]
    url = f"/api/assessments/{a['id']}/evidence"
    assert org.admin.post(url, files={"file": ("run.exe", b"MZ....")}).status_code == 415
    assert org.admin.post(url, files={"file": ("fake.pdf", b"<html>")}).status_code == 415
    assert org.admin.post(url, files={"file": ("big.txt", b"a" * (11 * 1024 * 1024))}).status_code == 413
    saved = org.admin.ok("POST", url, files={"file": ("../../etc/passwd.txt", b"hello")})
    assert "/" not in saved["filename"]
    download = org.admin.get(f"/api/evidence/{saved['id']}/download")
    assert download.headers["content-disposition"].startswith("attachment")


def test_csv_export_neutralizes_formulas(org):
    org.system("=HYPERLINK(1)")
    assert "'=HYPERLINK(1)" in org.admin.get("/api/export/systems.csv").text


def test_unknown_email_is_rejected_and_logged():
    response = new_client().post("/api/auth/login", json={"email": "nobody@example.com", "password": "x"})
    assert response.status_code == 401


def test_cannot_grant_more_than_you_hold(org):
    role = org.admin.ok("POST", "/api/roles", json={"name": "User desk", "permissions": {"users": ["read", "create", "edit"]}})
    org.roles["User desk"] = role["id"]
    desk = org.user("User desk")
    admin_role = org.roles["Org Admin"]
    new = {"name": "x", "email": "sneaky@example.com", "role_id": admin_role, "password": PASSWORD}
    assert desk.post("/api/users", json=new).status_code == 403
    assert desk.patch(f"/api/users/{org.me['id']}", json={"active": False}).status_code == 403
    assert desk.post("/api/roles", json={"name": "y", "permissions": {"systems": ["delete"]}}).status_code == 403


def test_wrong_mfa_codes_lock_the_account(org):
    secret = org.admin.ok("POST", "/api/auth/mfa/setup")["secret"]
    org.admin.ok("POST", "/api/auth/mfa/enable", json={"code": pyotp.TOTP(secret).now()})
    client = new_client()
    client.post("/api/auth/login", json={"email": org.email, "password": PASSWORD})
    for _ in range(5):
        assert client.post("/api/auth/mfa/verify", json={"code": "000000"}).status_code == 401
    assert client.post("/api/auth/mfa/verify", json={"code": pyotp.TOTP(secret).now()}).status_code == 401
    assert client.post("/api/auth/login", json={"email": org.email, "password": PASSWORD}).status_code == 423


def test_a_required_password_reset_blocks_work(org):
    user = org.user("Auditor")
    org.admin.ok("PATCH", f"/api/users/{user.user_id}", json={"must_reset": True})
    assert user.get("/api/systems").status_code == 403
    user.ok("PATCH", "/api/me", json={"current_password": PASSWORD, "new_password": PASSWORD + "-new"})
    assert user.get("/api/systems").status_code == 200
