"""Request context, permissions, attribute-based visibility and the audit log."""
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, insert, select

from .db import T, get, one, tenant
from .security import token_hash

SESSION_COOKIE = "fa_session"
ACTIONS = ("read", "create", "edit", "delete")
FEATURES = ("frameworks", "systems", "assessments", "evidence", "policies", "risks",
            "plans", "reports", "ai", "users", "settings", "audit")


def _perms(**features: str) -> dict:
    letters = dict(zip("rced", ACTIONS))
    return {f: [letters[c] for c in v] for f, v in features.items()}


DEFAULT_ROLES = {
    "Org Admin": {f: list(ACTIONS) for f in FEATURES},
    "Compliance Manager": {**{f: list(ACTIONS) for f in FEATURES},
                           **_perms(users="r", settings="r", audit="r")},
    "Control Owner": _perms(frameworks="r", systems="r", assessments="re", evidence="rc",
                            policies="r", risks="r", plans="re", reports="r", ai="rc"),
    "Auditor": {f: ["read"] for f in FEATURES},
}


@dataclass
class Ctx:
    conn: object
    user: dict
    org: dict | None
    permissions: dict
    is_org_admin: bool
    mfa_setup_required: bool
    session: dict
    ip: str

    @property
    def org_id(self) -> int:
        if self.org is None:
            raise HTTPException(403, "This needs an organization account")
        return self.org["id"]

    def can(self, feature: str, action: str) -> bool:
        return action in self.permissions.get(feature, [])

    # ----- attribute limits: a user must hold every tag on a system to see it -----
    def visible_systems(self):
        """Subquery of system ids this user may see; apply to every system-linked query."""
        query = select(T.systems.c.id)
        if not self.is_org_admin:
            query = query.where(T.systems.c.attributes.contained_by(self.user["attributes"]))
        return query

    def system(self, system_id: int) -> dict:
        row = one(self.conn, select(T.systems).where(
            T.systems.c.id == system_id, T.systems.c.id.in_(self.visible_systems())))
        if not row:
            raise HTTPException(404, "System not found")
        return row

    def row(self, table, row_id: int, label: str = "Record") -> dict:
        """Fetch under RLS; rows of other organizations do not exist for us."""
        row = get(self.conn, table, row_id)
        if not row or (row.get("system_id") and not self.sees(row["system_id"])):
            raise HTTPException(404, f"{label} not found")
        return row

    def sees(self, system_id: int) -> bool:
        q = self.visible_systems().where(T.systems.c.id == system_id)
        return self.conn.execute(select(func.count()).select_from(q.subquery())).scalar() > 0

    def audit(self, action: str, entity_type: str | None = None, entity_id=None, before=None, after=None):
        write_audit(self.conn, self.org["id"] if self.org else None, self.user["id"], self.user["email"],
                    action, entity_type, entity_id, before, after, self.ip)


def write_audit(conn, org_id, user_id, actor, action, entity_type=None, entity_id=None,
                before=None, after=None, ip=""):
    hidden = {"password_hash", "mfa_secret", "text_content", "embedding"}

    def clean(value):
        if isinstance(value, dict):
            value = {k: v for k, v in value.items() if k not in hidden}
        return None if value is None else jsonable_encoder(value)

    # inline(): no RETURNING, which would need SELECT rights on rows without an organization.
    conn.execute(insert(T.audit_log).inline().values(
        org_id=org_id, user_id=user_id, actor=actor, action=action, entity_type=entity_type,
        entity_id=None if entity_id is None else str(entity_id),
        before=clean(before), after=clean(after), ip=ip))


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def get_session_ctx(request: Request):
    """Signed-in user, possibly still needing to enrol MFA. Commits before the response."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "Sign in required")
    digest = token_hash(token)
    with tenant(None) as conn:
        found = conn.execute(select(func.auth_find_session(digest).table_valued("user_id", "org_id"))).first()
    if not found:
        raise HTTPException(401, "Your session has ended. Sign in again.")
    with tenant(found.org_id, found.user_id) as conn:
        session = one(conn, select(T.sessions).where(T.sessions.c.token_hash == digest))
        user = get(conn, T.users, found.user_id)
        if not session or not user or not user["active"]:
            raise HTTPException(401, "Sign in required")
        if session["mfa_pending"]:
            raise HTTPException(401, "Enter your authentication code")
        if request.method not in ("GET", "HEAD", "OPTIONS") and \
                request.headers.get("x-csrf-token") != session["csrf_token"]:
            raise HTTPException(403, "Missing or wrong CSRF token")
        org = get(conn, T.organizations, user["org_id"]) if user["org_id"] else None
        if org and org["status"] != "active":
            raise HTTPException(403, "This organization is suspended")
        role = get(conn, T.roles, user["role_id"]) if user["role_id"] else None
        yield Ctx(conn=conn, user=user, org=org, permissions=role["permissions"] if role else {},
                  is_org_admin=bool(role and role["is_system"] and role["name"] == "Org Admin"),
                  mfa_setup_required=bool(role and role["requires_mfa"] and not user["mfa_enabled"]),
                  session=session, ip=client_ip(request))


session_ctx = Depends(get_session_ctx, scope="function")


def get_ctx(ctx: Ctx = session_ctx) -> Ctx:
    if ctx.mfa_setup_required:
        raise HTTPException(403, "Set up multi-factor authentication to continue")
    if ctx.user["must_reset"]:
        raise HTTPException(403, "Change your password to continue")
    return ctx


current = Depends(get_ctx, scope="function")


def require(feature: str, action: str = "read"):
    def check(ctx: Ctx = current) -> Ctx:
        if ctx.org is None or not ctx.can(feature, action):
            # Separate transaction: the request's own one is rolled back by the error.
            org_id = ctx.org["id"] if ctx.org else None
            with tenant(org_id, ctx.user["id"]) as conn:
                write_audit(conn, org_id, ctx.user["id"], ctx.user["email"], "access.denied",
                            feature, None, None, {"action": action}, ctx.ip)
            raise HTTPException(403, f"You do not have permission to {action} {feature}")
        return ctx

    return Depends(check, scope="function")
