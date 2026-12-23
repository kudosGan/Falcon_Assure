"""Risk register, action plans and policies."""
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from ..auth import Ctx, require
from ..db import T, add, change, get, remove, rows
from ..services import compliance, risk as scoring, search
from .systems import assessment_rows, names

router = APIRouter(prefix="/api")


def visible(ctx: Ctx, table):
    """Rows with no system, or a system this user may see."""
    return or_(table.c.system_id.is_(None), table.c.system_id.in_(ctx.visible_systems()))


def check_links(ctx: Ctx, system_id=None, owner_id=None, assessment_id=None):
    if system_id:
        ctx.system(system_id)
    if owner_id:
        ctx.row(T.users, owner_id, "User")
    if assessment_id:
        a = ctx.row(T.assessments, assessment_id, "Assessment")
        ctx.system(a["system_id"])


# ---------- risks ----------

class RiskIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    system_id: int | None = None
    likelihood: int = Field(ge=1, le=5)
    impact: int = Field(ge=1, le=5)
    residual_likelihood: int = Field(ge=1, le=5)
    residual_impact: int = Field(ge=1, le=5)
    status: str = Field(default="unaddressed", pattern="^(unaddressed|accepted|avoided|mitigated)$")
    owner_id: int | None = None
    treatment: str = ""
    assessment_id: int | None = None


def risk_rows(ctx: Ctx) -> list[dict]:
    r = T.risks
    users = names(ctx)
    systems = {x[0]: x[1] for x in ctx.conn.execute(select(T.systems.c.id, T.systems.c.name))}
    found = [scoring.decorate(x) | {"owner": users.get(x["owner_id"], ""),
                                    "system": systems.get(x["system_id"], "Organization-wide")}
             for x in rows(ctx.conn, select(r).where(visible(ctx, r)))]
    return sorted(found, key=lambda x: (-x["residual_score"], x["id"]))


def save_risk(ctx: Ctx, risk: dict):
    search.index(ctx.conn, ctx.org_id, "risk", risk["id"], risk["title"],
                 f"{risk['title']}. {risk['description']} Treatment: {risk['treatment']}. "
                 f"Status {risk['status']}.", risk["system_id"])
    compliance.take_snapshot(ctx.conn, ctx.org_id)


@router.get("/risks")
def list_risks(ctx: Ctx = require("risks")):
    return risk_rows(ctx)


@router.post("/risks", status_code=201)
def create_risk(body: RiskIn, ctx: Ctx = require("risks", "create")):
    check_links(ctx, body.system_id, body.owner_id, body.assessment_id)
    risk = add(ctx.conn, T.risks, org_id=ctx.org_id, **body.model_dump())
    save_risk(ctx, risk)
    ctx.audit("risk.create", "risk", risk["id"], after=risk)
    return scoring.decorate(risk)


@router.put("/risks/{risk_id}")
def edit_risk(risk_id: int, body: RiskIn, ctx: Ctx = require("risks", "edit")):
    before = ctx.row(T.risks, risk_id, "Risk")
    check_links(ctx, body.system_id, body.owner_id, body.assessment_id)
    after = change(ctx.conn, T.risks, risk_id, **body.model_dump())
    save_risk(ctx, after)
    ctx.audit("risk.edit", "risk", risk_id, before, after)
    return scoring.decorate(after)


@router.delete("/risks/{risk_id}", status_code=204)
def delete_risk(risk_id: int, ctx: Ctx = require("risks", "delete")):
    before = ctx.row(T.risks, risk_id, "Risk")
    ctx.conn.execute(update(T.tasks).where(T.tasks.c.risk_id == risk_id).values(risk_id=None))
    remove(ctx.conn, T.risks, risk_id)
    search.drop(ctx.conn, "risk", risk_id)
    compliance.take_snapshot(ctx.conn, ctx.org_id)
    ctx.audit("risk.delete", "risk", risk_id, before)


@router.get("/risk-dashboard")
def risk_dashboard(ctx: Ctx = require("risks")):
    found = risk_rows(ctx)
    since = date.today() - timedelta(days=30)
    # Snapshots are organization-wide, so attribute-limited users get no trend.
    trend = []
    if ctx.is_org_admin or not ctx.user["attributes"] and not restricted(ctx):
        trend = [{"day": str(s["day"]), "score": s["data"]["risk"]["score"], **s["data"]["risk"]["by_level"]}
                 for s in rows(ctx.conn, select(T.snapshots).where(T.snapshots.c.day >= since)
                               .order_by(T.snapshots.c.day))]
    weak = []
    for system in rows(ctx.conn, select(T.systems).where(T.systems.c.id.in_(ctx.visible_systems()))):
        counts = compliance.counts(ctx.conn, T.assessments.c.system_id == system["id"])
        if counts["deficient"] or counts["incomplete"]:
            weak.append({"id": system["id"], "name": system["name"], **counts})
    return scoring.summary(found) | {
        "matrix": scoring.matrix(found), "likelihood": scoring.LIKELIHOOD, "impact": scoring.IMPACT,
        "top": [r for r in found if r["status"] != "avoided"][:5], "trend": trend,
        "weak_systems": sorted(weak, key=lambda w: -w["deficient"])}


def restricted(ctx: Ctx) -> bool:
    """True when some system is hidden from this user by attributes."""
    total = ctx.conn.execute(select(func.count()).select_from(T.systems)).scalar()
    seen = ctx.conn.execute(select(func.count()).select_from(ctx.visible_systems().subquery())).scalar()
    return seen < total


# ---------- action plans ----------

class PlanIn(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    description: str = ""
    system_id: int | None = None
    owner_id: int | None = None


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    parent_id: int | None = None
    depends_on: int | None = None
    assignee_id: int | None = None
    start_date: date
    due_date: date
    status: str = Field(default="todo", pattern="^(todo|doing|done)$")
    is_milestone: bool = False
    resources: str = ""
    assessment_id: int | None = None
    risk_id: int | None = None


def plan_view(ctx: Ctx, plan: dict) -> dict:
    users = names(ctx)
    tasks = rows(ctx.conn, select(T.tasks).where(T.tasks.c.plan_id == plan["id"])
                 .order_by(T.tasks.c.start_date, T.tasks.c.id))
    done = sum(t["status"] == "done" for t in tasks)
    overdue = sum(t["status"] != "done" and t["due_date"] < date.today() for t in tasks)
    return plan | {"owner": users.get(plan["owner_id"], ""),
                   "tasks": [t | {"assignee": users.get(t["assignee_id"], "")} for t in tasks],
                   "progress": round(100 * done / len(tasks)) if tasks else 0, "overdue": overdue}


@router.get("/plans")
def list_plans(ctx: Ctx = require("plans")):
    p = T.plans
    return [plan_view(ctx, x) for x in rows(ctx.conn, select(p).where(visible(ctx, p)).order_by(p.c.id))]


@router.get("/plans/{plan_id}")
def read_plan(plan_id: int, ctx: Ctx = require("plans")):
    return plan_view(ctx, ctx.row(T.plans, plan_id, "Plan"))


@router.post("/plans", status_code=201)
def create_plan(body: PlanIn, ctx: Ctx = require("plans", "create")):
    check_links(ctx, body.system_id, body.owner_id)
    plan = add(ctx.conn, T.plans, org_id=ctx.org_id, **body.model_dump())
    ctx.audit("plan.create", "plan", plan["id"], after=plan)
    return plan_view(ctx, plan)


@router.delete("/plans/{plan_id}", status_code=204)
def delete_plan(plan_id: int, ctx: Ctx = require("plans", "delete")):
    before = ctx.row(T.plans, plan_id, "Plan")
    remove(ctx.conn, T.plans, plan_id)
    ctx.audit("plan.delete", "plan", plan_id, before)


def check_task(ctx: Ctx, plan_id: int, body: TaskIn, task_id: int | None = None):
    check_links(ctx, owner_id=body.assignee_id, assessment_id=body.assessment_id)
    if body.risk_id:
        ctx.row(T.risks, body.risk_id, "Risk")
    if body.due_date < body.start_date:
        raise HTTPException(422, "The due date is before the start date")
    for field in ("parent_id", "depends_on"):
        seen, ref = {task_id}, getattr(body, field)
        while ref:  # walk the chain to reject cycles and cross-plan links
            if ref in seen:
                raise HTTPException(422, f"{field} would create a loop")
            seen.add(ref)
            other = ctx.row(T.tasks, ref, "Task")
            if other["plan_id"] != plan_id:
                raise HTTPException(422, "Linked tasks must be in the same plan")
            ref = other[field]


def task_saved(ctx: Ctx, task: dict, previous_assignee: int | None = None):
    if task["assignee_id"] and task["assignee_id"] not in (previous_assignee, ctx.user["id"]):
        compliance.notify(ctx.conn, ctx.org_id, task["assignee_id"],
                          f"Task assigned to you: {task['title']}", f"/app/plans/{task['plan_id']}")
    # A finished treatment does not close a risk by itself; tell its owner to re-rate it.
    if task["status"] == "done" and task["risk_id"]:
        risk = get(ctx.conn, T.risks, task["risk_id"])
        if risk and risk["status"] == "unaddressed":
            compliance.notify(ctx.conn, ctx.org_id, risk["owner_id"],
                              f"Review the risk '{risk['title']}': a treatment task is done", "/app/risks")
    compliance.take_snapshot(ctx.conn, ctx.org_id)


@router.post("/plans/{plan_id}/tasks", status_code=201)
def create_task(plan_id: int, body: TaskIn, ctx: Ctx = require("plans", "edit")):
    ctx.row(T.plans, plan_id, "Plan")
    check_task(ctx, plan_id, body)
    task = add(ctx.conn, T.tasks, org_id=ctx.org_id, plan_id=plan_id, **body.model_dump())
    task_saved(ctx, task)
    ctx.audit("task.create", "task", task["id"], after=task)
    return task


def find_task(ctx: Ctx, task_id: int) -> dict:
    task = ctx.row(T.tasks, task_id, "Task")
    ctx.row(T.plans, task["plan_id"], "Task")
    return task


@router.put("/tasks/{task_id}")
def edit_task(task_id: int, body: TaskIn, ctx: Ctx = require("plans", "edit")):
    before = find_task(ctx, task_id)
    check_task(ctx, before["plan_id"], body, task_id)
    after = change(ctx.conn, T.tasks, task_id, **body.model_dump())
    task_saved(ctx, after, before["assignee_id"])
    ctx.audit("task.edit", "task", task_id, before, after)
    return after


@router.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: int, ctx: Ctx = require("plans", "delete")):
    before = find_task(ctx, task_id)
    ctx.conn.execute(update(T.tasks).where(T.tasks.c.depends_on == task_id).values(depends_on=None))
    remove(ctx.conn, T.tasks, task_id)
    ctx.audit("task.delete", "task", task_id, before)


# ---------- policies ----------

class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    body: str = ""
    owner_id: int | None = None
    review_due: date | None = None
    control_pks: list[int] = []
    ai_generated: bool = False


class PolicyPatch(BaseModel):
    name: str | None = None
    status: str | None = Field(default=None, pattern="^(draft|published|retired)$")
    owner_id: int | None = None
    review_due: date | None = None
    assessment_status: str | None = Field(default=None, pattern="^(incomplete|compliant|deficient)$")
    maturity: int | None = Field(default=None, ge=0, le=5)
    control_pks: list[int] | None = None
    body: str | None = None  # a new body creates a new version
    ai_generated: bool = False


def set_controls(ctx: Ctx, policy_id: int, pks: list[int]):
    pc = T.policy_controls
    ctx.conn.execute(delete(pc).where(pc.c.policy_id == policy_id))
    for pk in dict.fromkeys(pks):
        ctx.row(T.controls, pk, "Control")
        ctx.conn.execute(pc.insert().values(org_id=ctx.org_id, policy_id=policy_id, control_pk=pk))


def add_version(ctx: Ctx, policy: dict, body: str, ai: bool):
    add(ctx.conn, T.policy_versions, org_id=ctx.org_id, policy_id=policy["id"], version=policy["current_version"],
        body=body, ai_generated=ai, created_by=ctx.user["id"])
    search.index(ctx.conn, ctx.org_id, "policy", policy["id"], policy["name"], f"{policy['name']}. {body}")


def policy_view(ctx: Ctx, policy: dict) -> dict:
    pc, c, v = T.policy_controls, T.controls, T.policy_versions
    used = ctx.conn.execute(select(func.count(func.distinct(T.assessments.c.system_id)))
                            .where(T.assessments.c.policy_id == policy["id"])).scalar()
    return policy | {
        "owner": names(ctx).get(policy["owner_id"], ""), "systems_using": used,
        "review_overdue": bool(policy["review_due"] and policy["review_due"] < date.today()),
        "controls": rows(ctx.conn, select(c.c.id, c.c.control_id, c.c.title).join(pc, pc.c.control_pk == c.c.id)
                         .where(pc.c.policy_id == policy["id"]).order_by(c.c.sort)),
        "versions": rows(ctx.conn, select(v).where(v.c.policy_id == policy["id"]).order_by(desc(v.c.version)))}


@router.get("/policies")
def list_policies(ctx: Ctx = require("policies")):
    return [policy_view(ctx, p) for p in rows(ctx.conn, select(T.policies).order_by(T.policies.c.name))]


@router.get("/policies/{policy_id}")
def read_policy(policy_id: int, ctx: Ctx = require("policies")):
    return policy_view(ctx, ctx.row(T.policies, policy_id, "Policy"))


@router.post("/policies", status_code=201)
def create_policy(body: PolicyIn, ctx: Ctx = require("policies", "create")):
    check_links(ctx, owner_id=body.owner_id)
    policy = add(ctx.conn, T.policies, org_id=ctx.org_id, name=body.name, owner_id=body.owner_id,
                 review_due=body.review_due)
    add_version(ctx, policy, body.body, body.ai_generated)
    set_controls(ctx, policy["id"], body.control_pks)
    ctx.audit("policy.create", "policy", policy["id"], after=policy)
    return policy_view(ctx, policy)


@router.patch("/policies/{policy_id}")
def edit_policy(policy_id: int, body: PolicyPatch, ctx: Ctx = require("policies", "edit")):
    before = ctx.row(T.policies, policy_id, "Policy")
    values = body.model_dump(exclude_unset=True, exclude={"control_pks", "body", "ai_generated"})
    check_links(ctx, owner_id=values.get("owner_id"))
    values = {k: v for k, v in values.items() if v is not None or k in ("review_due", "owner_id", "maturity")}
    if body.body is not None:
        values["current_version"] = before["current_version"] + 1
    after = change(ctx.conn, T.policies, policy_id, **values) if values else before
    if body.body is not None:
        add_version(ctx, after, body.body, body.ai_generated)
    if body.control_pks is not None:
        set_controls(ctx, policy_id, body.control_pks)
    ctx.audit("policy.edit", "policy", policy_id, before, after)
    return policy_view(ctx, after)


@router.post("/policies/{policy_id}/apply")
def apply_policy(policy_id: int, ctx: Ctx = require("assessments", "create")):
    """Apply the policy's assessment to every system that uses one of its controls."""
    policy = ctx.row(T.policies, policy_id, "Policy")
    if policy["status"] != "published":
        raise HTTPException(409, "Publish the policy before applying it")
    a, pc = T.assessments, T.policy_controls
    targets = rows(ctx.conn, select(a).where(
        a.c.control_pk.in_(select(pc.c.control_pk).where(pc.c.policy_id == policy_id)),
        a.c.inherited_from.is_(None), a.c.system_id.in_(ctx.visible_systems())))
    for before in targets:
        after = change(ctx.conn, a, before["id"], policy_id=policy_id, status=policy["assessment_status"],
                       maturity=policy["maturity"], review_state="draft", approved_by=None, approved_at=None,
                       statement=before["statement"] or f"Addressed by the policy '{policy['name']}' "
                                                        f"(version {policy['current_version']}).",
                       updated_at=func.now())
        compliance.assessment_changed(ctx.conn, before, after, ctx.user["id"])
    ctx.audit("policy.apply", "policy", policy_id, after={"assessments": len(targets)})
    return {"updated": len(targets), "systems": len({t["system_id"] for t in targets})}
