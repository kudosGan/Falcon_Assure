"""Sign-up, sign-in, MFA, users, roles, organization settings, audit log, notifications."""
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, desc, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from .. import security
from ..auth import (ACTIONS, DEFAULT_ROLES, FEATURES, SESSION_COOKIE, Ctx, client_ip, current,
                    require, session_ctx, write_audit)
from ..config import settings
from ..db import T, add, change, get, one, rows, set_tenant, tenant

router = APIRouter(prefix="/api")
login_limiter = security.RateLimiter(limit=20, seconds=60)
LOCK_AFTER, LOCK_MINUTES = 5, 15


def now():
    return datetime.now(timezone.utc)


class SignUp(BaseModel):
    organization: str = Field(min_length=2, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=security.MIN_PASSWORD, max_length=200)


class Credentials(BaseModel):
    email: str
    password: str


class Code(BaseModel):
    code: str


def create_organization(conn, name: str, slug: str) -> tuple[int, dict]:
    """Create an org with its default roles; leaves the transaction scoped to it."""
    org_id = conn.execute(select(func.org_create(name, slug))).scalar()
    set_tenant(conn, org_id)
    roles = {}
    for role_name, permissions in DEFAULT_ROLES.items():
        roles[role_name] = add(conn, T.roles, org_id=org_id, name=role_name,
                               permissions=permissions, is_system=True)["id"]
    return org_id, roles


def start_session(conn, response: Response, user: dict, mfa_pending: bool) -> str:
    token, csrf = security.new_token(), security.new_token()
    # Core insert without RETURNING: the SELECT policy must not be needed to write it.
    conn.execute(insert(T.sessions).values(
        token_hash=security.token_hash(token), user_id=user["id"], org_id=user["org_id"],
        csrf_token=csrf, mfa_pending=mfa_pending,
        expires_at=now() + timedelta(hours=settings.session_hours)))
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=settings.cookie_secure,
                        samesite="lax", max_age=settings.session_hours * 3600, path="/")
    return csrf


@router.get("/config", tags=["public"])
def public_config():
    with tenant(None) as conn:
        orgs = conn.execute(select(func.org_count())).scalar()
    return {"product_name": settings.product_name, "academy_url": settings.academy_url,
            "deployment_mode": settings.deployment_mode,
            "demo_mode": settings.demo_mode,
            "signup_open": settings.deployment_mode == "multi" or orgs == 0}


@router.post("/auth/signup", status_code=201)
def sign_up(body: SignUp, request: Request, response: Response):
    if not login_limiter.allow(f"signup:{client_ip(request)}"):
        raise HTTPException(429, "Too many attempts. Try again in a minute.")
    slug = re.sub(r"[^a-z0-9]+", "-", body.organization.lower()).strip("-") or "org"
    try:
        with tenant(None) as conn:
            if settings.deployment_mode == "single" and conn.execute(select(func.org_count())).scalar():
                raise HTTPException(403, "This installation already has its organization")
            org_id, roles = create_organization(conn, body.organization, slug)
            user = add(conn, T.users, org_id=org_id, email=body.email.lower(), name=body.name,
                       password_hash=security.hash_password(body.password), role_id=roles["Org Admin"])
            write_audit(conn, org_id, user["id"], user["email"], "org.create", "organization", org_id,
                        ip=client_ip(request))
            csrf = start_session(conn, response, user, False)
    except IntegrityError:
        raise HTTPException(409, "That organization name or email is already in use")
    return {"csrf_token": csrf}


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response):
    ip = client_ip(request)
    if not login_limiter.allow(f"login:{ip}:{body.email.lower()}"):
        raise HTTPException(429, "Too many attempts. Try again in a minute.")
    with tenant(None) as conn:
        found = conn.execute(select(func.auth_find_user(body.email).table_valued("user_id", "org_id"))).first()
        if not found:
            security.verify_password(security.DUMMY_HASH, body.password)
            write_audit(conn, None, None, body.email, "auth.failed", ip=ip)
    if not found:
        raise HTTPException(401, "Wrong email or password")

    failure, result = None, None
    with tenant(found.org_id, found.user_id) as conn:
        user = get(conn, T.users, found.user_id)
        if not user["active"]:
            failure = (401, "Wrong email or password")
        elif user["locked_until"] and user["locked_until"] > now():
            failure = (423, "Account locked after failed attempts. Try again later.")
        elif not security.verify_password(user["password_hash"], body.password):
            attempts = user["failed_logins"] + 1
            locked = attempts >= LOCK_AFTER
            change(conn, T.users, user["id"], failed_logins=0 if locked else attempts,
                   locked_until=now() + timedelta(minutes=LOCK_MINUTES) if locked else None)
            write_audit(conn, user["org_id"], user["id"], user["email"],
                        "auth.locked" if locked else "auth.failed", ip=ip)
            failure = (401, "Wrong email or password")
        else:
            if not user["mfa_enabled"]:  # with MFA the counter clears after the code
                change(conn, T.users, user["id"], failed_logins=0, locked_until=None)
            csrf = start_session(conn, response, user, user["mfa_enabled"])
            write_audit(conn, user["org_id"], user["id"], user["email"], "auth.password_ok", ip=ip)
            result = {"mfa_required": user["mfa_enabled"], "csrf_token": csrf}
    if failure:
        raise HTTPException(*failure)
    return result


@router.post("/auth/mfa/verify")
def mfa_verify(body: Code, request: Request):
    token = request.cookies.get(SESSION_COOKIE, "")
    digest = security.token_hash(token)
    if not login_limiter.allow(f"mfa:{digest}"):
        raise HTTPException(429, "Too many attempts. Try again in a minute.")
    with tenant(None) as conn:
        found = conn.execute(select(func.auth_find_session(digest).table_valued("user_id", "org_id"))).first()
    if not found:
        raise HTTPException(401, "Sign in again")
    with tenant(found.org_id, found.user_id) as conn:
        session = one(conn, select(T.sessions).where(T.sessions.c.token_hash == digest))
        user = get(conn, T.users, found.user_id)
        locked = bool(user["locked_until"] and user["locked_until"] > now())
        ok = not locked and security.verify_totp(user["mfa_secret"] or "", body.code)
        if not ok and not locked:
            attempts = user["failed_logins"] + 1
            change(conn, T.users, user["id"], failed_logins=0 if attempts >= LOCK_AFTER else attempts,
                   locked_until=now() + timedelta(minutes=LOCK_MINUTES) if attempts >= LOCK_AFTER else None)
        if ok:
            change(conn, T.users, user["id"], failed_logins=0, locked_until=None)
            conn.execute(update(T.sessions).where(T.sessions.c.token_hash == digest).values(mfa_pending=False))
        write_audit(conn, user["org_id"], user["id"], user["email"],
                    "auth.signed_in" if ok else "auth.mfa_failed", ip=client_ip(request))
    if not ok:
        raise HTTPException(401, "That code is not valid")
    return {"csrf_token": session["csrf_token"]}


@router.post("/auth/mfa/setup")
def mfa_setup(ctx: Ctx = session_ctx):
    if ctx.user["mfa_enabled"]:
        raise HTTPException(409, "MFA is already on")
    secret = security.new_totp_secret()
    change(ctx.conn, T.users, ctx.user["id"], mfa_secret=secret)
    return {"secret": secret, "uri": security.totp_uri(secret, ctx.user["email"], settings.product_name)}


@router.post("/auth/mfa/enable")
def mfa_enable(body: Code, ctx: Ctx = session_ctx):
    if not ctx.user["mfa_secret"] or not security.verify_totp(ctx.user["mfa_secret"], body.code):
        raise HTTPException(400, "That code is not valid")
    change(ctx.conn, T.users, ctx.user["id"], mfa_enabled=True)
    ctx.audit("auth.mfa_enabled", "user", ctx.user["id"])
    return {"mfa_enabled": True}


@router.post("/auth/logout", status_code=204)
def logout(response: Response, ctx: Ctx = session_ctx):
    ctx.conn.execute(delete(T.sessions).where(T.sessions.c.token_hash == ctx.session["token_hash"]))
    ctx.audit("auth.signed_out")
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me")
def me(ctx: Ctx = session_ctx):
    u = ctx.user
    return {"id": u["id"], "name": u["name"], "email": u["email"], "language": u["language"],
            "is_platform_admin": u["is_platform_admin"], "mfa_enabled": u["mfa_enabled"],
            "mfa_setup_required": ctx.mfa_setup_required, "must_reset": u["must_reset"],
            "permissions": ctx.permissions, "csrf_token": ctx.session["csrf_token"],
            "organization": ctx.org and {"id": ctx.org["id"], "name": ctx.org["name"],
                                         "is_demo": ctx.org["is_demo"]}}


class ProfilePatch(BaseModel):
    language: str | None = Field(default=None, pattern="^(en|fr)$")
    current_password: str | None = None
    new_password: str | None = Field(default=None, min_length=security.MIN_PASSWORD, max_length=200)


@router.patch("/me")
def update_me(body: ProfilePatch, ctx: Ctx = session_ctx):
    values = {}
    if body.language:
        values["language"] = body.language
    if body.new_password:
        if not security.verify_password(ctx.user["password_hash"], body.current_password or ""):
            raise HTTPException(400, "Current password is wrong")
        values |= {"password_hash": security.hash_password(body.new_password), "must_reset": False}
        ctx.conn.execute(delete(T.sessions).where(
            T.sessions.c.user_id == ctx.user["id"], T.sessions.c.token_hash != ctx.session["token_hash"]))
        ctx.audit("auth.password_changed", "user", ctx.user["id"])
    if values:
        change(ctx.conn, T.users, ctx.user["id"], **values)
    return {"ok": True}


# ---------- users ----------

def public_user(u: dict, roles: dict) -> dict:
    return {k: u[k] for k in ("id", "name", "email", "role_id", "active", "attributes",
                              "mfa_enabled", "must_reset")} | {
        "role": roles.get(u["role_id"], ""),
        "locked": bool(u["locked_until"] and u["locked_until"] > now())}


def role_names(ctx: Ctx) -> dict:
    return {r["id"]: r["name"] for r in rows(ctx.conn, select(T.roles))}


@router.get("/users")
def list_users(ctx: Ctx = current):
    """Every member needs names for owner pickers; the rest needs users:read."""
    ctx.org_id
    names = role_names(ctx)
    found = rows(ctx.conn, select(T.users).order_by(T.users.c.name))
    if not ctx.can("users", "read"):
        return [{"id": u["id"], "name": u["name"]} for u in found]
    return [public_user(u, names) for u in found]


@router.get("/users/{user_id}")
def user_detail(user_id: int, ctx: Ctx = require("users")):
    user = ctx.row(T.users, user_id, "User")
    role = get(ctx.conn, T.roles, user["role_id"])
    tasks = rows(ctx.conn, select(T.tasks).where(T.tasks.c.assignee_id == user_id).order_by(T.tasks.c.due_date))
    activity = rows(ctx.conn, select(T.audit_log).where(T.audit_log.c.user_id == user_id)
                    .order_by(desc(T.audit_log.c.id)).limit(50))
    return public_user(user, role_names(ctx)) | {
        "tasks": tasks, "activity": activity, "permissions": role["permissions"] if role else {},
        "counts": {"tasks": len(tasks), "roles": 1 if role else 0, "attributes": len(user["attributes"])}}


class UserIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    role_id: int
    password: str = Field(min_length=security.MIN_PASSWORD, max_length=200)
    attributes: list[str] = []


class UserPatch(BaseModel):
    name: str | None = None
    role_id: int | None = None
    active: bool | None = None
    attributes: list[str] | None = None
    must_reset: bool | None = None
    unlock: bool = False


@router.post("/users", status_code=201)
def create_user(body: UserIn, ctx: Ctx = require("users", "create")):
    within_own(ctx, ctx.row(T.roles, body.role_id, "Role")["permissions"])
    try:
        user = add(ctx.conn, T.users, org_id=ctx.org_id, email=body.email.lower(), name=body.name,
                   role_id=body.role_id, attributes=body.attributes, must_reset=not settings.demo_mode,
                   password_hash=security.hash_password(body.password))
    except IntegrityError:
        raise HTTPException(409, "That email is already in use")
    ctx.audit("user.create", "user", user["id"], after=user)
    return public_user(user, role_names(ctx))


@router.patch("/users/{user_id}")
def edit_user(user_id: int, body: UserPatch, ctx: Ctx = require("users", "edit")):
    before = ctx.row(T.users, user_id, "User")
    values = body.model_dump(exclude_none=True, exclude={"unlock"})
    if body.unlock:
        values |= {"locked_until": None, "failed_logins": 0}
    if before["role_id"]:
        within_own(ctx, ctx.row(T.roles, before["role_id"], "Role")["permissions"])
    if body.role_id:
        within_own(ctx, ctx.row(T.roles, body.role_id, "Role")["permissions"])
    if user_id == ctx.user["id"] and (body.active is False or
                                      (body.role_id and body.role_id != before["role_id"])):
        raise HTTPException(400, "You cannot disable yourself or change your own role")
    after = change(ctx.conn, T.users, user_id, **values) if values else before
    if body.active is False:
        ctx.conn.execute(delete(T.sessions).where(T.sessions.c.user_id == user_id))
    ctx.audit("user.edit", "user", user_id, before, after)
    return public_user(after, role_names(ctx))


# ---------- roles ----------

class RoleIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    permissions: dict[str, list[str]]
    requires_mfa: bool = False


def within_own(ctx: Ctx, permissions: dict):
    """Nobody can hand out, or manage an account holding, more access than they have."""
    if any(not ctx.can(feature, action) for feature, actions in permissions.items() for action in actions):
        raise HTTPException(403, "That role has permissions you do not hold yourself")


def check_permissions(permissions: dict):
    for feature, actions in permissions.items():
        if feature not in FEATURES or not set(actions) <= set(ACTIONS):
            raise HTTPException(422, f"Unknown permission: {feature} {actions}")


@router.get("/roles")
def list_roles(ctx: Ctx = require("users")):
    return rows(ctx.conn, select(T.roles).order_by(T.roles.c.id))


@router.post("/roles", status_code=201)
def create_role(body: RoleIn, ctx: Ctx = require("users", "create")):
    check_permissions(body.permissions)
    within_own(ctx, body.permissions)
    try:
        role = add(ctx.conn, T.roles, org_id=ctx.org_id, **body.model_dump())
    except IntegrityError:
        raise HTTPException(409, "A role with that name exists")
    ctx.audit("role.create", "role", role["id"], after=role)
    return role


@router.put("/roles/{role_id}")
def edit_role(role_id: int, body: RoleIn, ctx: Ctx = require("users", "edit")):
    check_permissions(body.permissions)
    before = ctx.row(T.roles, role_id, "Role")
    within_own(ctx, before["permissions"])
    within_own(ctx, body.permissions if not before["is_system"] else {})
    # Built-in roles keep their name and permissions; only the MFA requirement changes.
    values = {"requires_mfa": body.requires_mfa} if before["is_system"] else body.model_dump()
    after = change(ctx.conn, T.roles, role_id, **values)
    ctx.audit("role.edit", "role", role_id, before, after)
    return after


# ---------- organization settings ----------

class OrgPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    ai_enabled: bool | None = None
    ai_provider: str | None = Field(default=None, pattern="^(claude|ollama|mock)$")
    ai_token_limit: int | None = Field(default=None, ge=0)
    workflow: dict[str, bool] | None = None


@router.get("/organization")
def organization(ctx: Ctx = require("settings")):
    return ctx.org


@router.patch("/organization")
def edit_organization(body: OrgPatch, ctx: Ctx = require("settings", "edit")):
    values = body.model_dump(exclude_none=True)
    if body.workflow is not None:
        values["workflow"] = ctx.org["workflow"] | {k: v for k, v in body.workflow.items()
                                                     if k in ctx.org["workflow"]}
    after = change(ctx.conn, T.organizations, ctx.org_id, **values) if values else ctx.org
    ctx.audit("organization.edit", "organization", ctx.org_id, ctx.org, after)
    return after


@router.get("/audit")
def audit_log(ctx: Ctx = require("audit"), limit: int = 200, action: str = ""):
    query = select(T.audit_log).order_by(desc(T.audit_log.c.id)).limit(min(limit, 1000))
    if action:
        query = query.where(T.audit_log.c.action.startswith(action))
    return rows(ctx.conn, query)


# ---------- notifications ----------

@router.get("/notifications")
def notifications(ctx: Ctx = current):
    n = T.notifications
    return rows(ctx.conn, select(n).where(n.c.user_id == ctx.user["id"]).order_by(desc(n.c.id)).limit(50))


@router.post("/notifications/read", status_code=204)
def mark_read(ctx: Ctx = current):
    ctx.conn.execute(update(T.notifications).where(T.notifications.c.user_id == ctx.user["id"])
                     .values(is_read=True))


# ---------- platform administration (organization metadata only) ----------

class OrgStatus(BaseModel):
    status: str = Field(pattern="^(active|suspended)$")


def platform(ctx: Ctx):
    if not ctx.user["is_platform_admin"]:
        raise HTTPException(403, "Platform administrators only")


@router.get("/platform/organizations")
def platform_orgs(ctx: Ctx = current):
    platform(ctx)
    fn = func.platform_orgs(ctx.user["id"]).table_valued(
        "id", "name", "slug", "status", "plan", "users", "created_at")
    return rows(ctx.conn, select(fn))


@router.patch("/platform/organizations/{org_id}")
def platform_status(org_id: int, body: OrgStatus, ctx: Ctx = current):
    platform(ctx)
    if not ctx.conn.execute(select(func.platform_set_org_status(ctx.user["id"], org_id, body.status))).scalar():
        raise HTTPException(404, "Organization not found")
    ctx.audit("platform.org_status", "organization", org_id, after=body.model_dump())
    return {"ok": True}
