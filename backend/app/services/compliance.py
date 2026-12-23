"""Continuous status: what happens when an assessment, task or risk changes."""
from datetime import date

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from ..db import T, add, change, get, one, rows
from . import risk as risk_scoring

STATUSES = ("compliant", "deficient", "incomplete", "not_applicable")


def notify(conn, org_id: int, user_id: int | None, message: str, link: str = ""):
    if not user_id:
        return
    from .mail import send
    add(conn, T.notifications, org_id=org_id, user_id=user_id, message=message, link=link)
    user = get(conn, T.users, user_id)
    if user:
        send(user["email"], message, f"{message}\n\n{link}")


def record_history(conn, assessment: dict, user_id: int | None):
    keys = ("status", "maturity", "target_maturity", "priority", "statement", "review_state", "owner_id")
    add(conn, T.assessment_history, org_id=assessment["org_id"], assessment_id=assessment["id"],
        user_id=user_id, snapshot={k: assessment[k] for k in keys})


def assessment_changed(conn, before: dict, after: dict, user_id: int | None):
    record_history(conn, after, user_id)
    propagate(conn, after, user_id)
    if after["status"] == "deficient" and before["status"] != "deficient":
        flag_risk(conn, after)
    take_snapshot(conn, after["org_id"])


def propagate(conn, source: dict, user_id: int | None):
    """Systems that inherit this control from a common service follow it."""
    a = T.assessments
    values = {k: source[k] for k in ("status", "maturity", "statement", "review_state")}
    children = rows(conn, select(a).where(a.c.inherited_from == source["system_id"],
                                          a.c.control_pk == source["control_pk"]))
    for child in children:
        updated = change(conn, a, child["id"], **values, updated_at=func.now())
        record_history(conn, updated, user_id)
        if updated["status"] == "deficient" and child["status"] != "deficient":
            flag_risk(conn, updated)


def flag_risk(conn, assessment: dict):
    """A newly deficient control raises one open risk for that system."""
    r = T.risks
    if one(conn, select(r.c.id).where(r.c.assessment_id == assessment["id"], r.c.status == "unaddressed")):
        return
    control = get(conn, T.controls, assessment["control_pk"])
    system = get(conn, T.systems, assessment["system_id"])
    level = 4 if assessment["priority"] else 3
    add(conn, r, org_id=assessment["org_id"], system_id=system["id"], assessment_id=assessment["id"],
        title=f"Deficient control {control['control_id']}: {control['title']}",
        description="Raised automatically when the control was assessed as deficient.",
        likelihood=level, impact=level, residual_likelihood=level, residual_impact=level,
        owner_id=system["owner_id"])
    notify(conn, assessment["org_id"], system["owner_id"],
           f"New risk: {control['control_id']} is deficient on {system['name']}", "/app/risks")


def counts(conn, *where) -> dict:
    a = T.assessments
    found = dict(conn.execute(select(a.c.status, func.count()).where(*where).group_by(a.c.status)).all())
    return {s: found.get(s, 0) for s in STATUSES}


def take_snapshot(conn, org_id: int):
    """One row per organization per day; later changes the same day overwrite it."""
    risks = rows(conn, select(T.risks))
    data = {"compliance": counts(conn), "risk": risk_scoring.summary(risks)}
    stmt = upsert(T.snapshots).values(org_id=org_id, day=date.today(), data=data)
    conn.execute(stmt.on_conflict_do_update(index_elements=["org_id", "day"], set_={"data": data}))


def create_assessments(conn, org_id: int, system: dict, control_pks: list[int]) -> int:
    """Add the selected controls to a system; existing ones are left untouched."""
    a = T.assessments
    have = {r[0] for r in conn.execute(select(a.c.control_pk).where(a.c.system_id == system["id"]))}
    framework = get(conn, T.frameworks, system["framework_id"])
    new = [dict(org_id=org_id, system_id=system["id"], control_pk=pk, owner_id=system["owner_id"],
                target_maturity=framework["target_maturity"])
           for pk in dict.fromkeys(control_pks) if pk not in have]
    if new:
        conn.execute(a.insert(), new)
    take_snapshot(conn, org_id)
    return len(new)


def inherit(conn, system: dict, service: dict, user_id: int) -> int:
    a = T.assessments
    source = {r["control_pk"]: r for r in rows(conn, select(a).where(
        a.c.system_id == service["id"], a.c.inherited_from.is_(None)))}
    done = 0
    for child in rows(conn, select(a).where(a.c.system_id == system["id"])):
        parent = source.get(child["control_pk"])
        if not parent:
            continue
        conn.execute(update(a).where(a.c.id == child["id"]).values(
            inherited_from=service["id"], status=parent["status"], maturity=parent["maturity"],
            statement=parent["statement"], review_state=parent["review_state"], updated_at=func.now()))
        record_history(conn, get(conn, a, child["id"]), user_id)
        done += 1
    take_snapshot(conn, system["org_id"])
    return done
