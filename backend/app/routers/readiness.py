"""CPCSC readiness: official level facts and a guided checklist per system."""
from fastapi import APIRouter
from sqlalchemy import select

from ..auth import Ctx, require
from ..catalog import CPCSC, CPCSC_KEY
from ..db import T, one, rows
from .systems import assessment_rows

router = APIRouter(prefix="/api")


def steps(ctx: Ctx, system: dict) -> dict:
    records = assessment_rows(ctx, system["id"])
    planned = {r[0] for r in ctx.conn.execute(
        select(T.tasks.c.assessment_id).where(T.tasks.c.assessment_id.is_not(None)))}
    done = {
        "scope": bool(system["scope"].strip() and system["owner_id"]),
        "assess": bool(records) and all(r["status"] != "incomplete" for r in records),
        "evidence": bool(records) and all(
            r["evidence_count"] or r["inherited_from"] or r["policy_id"]
            for r in records if r["status"] == "compliant") and any(r["status"] == "compliant" for r in records),
        "plan": bool(records) and all(r["id"] in planned for r in records if r["status"] == "deficient")
                and all(r["status"] != "incomplete" for r in records),
        "met": bool(records) and all(r["status"] in ("compliant", "not_applicable") for r in records),
    }
    return {"id": system["id"], "name": system["name"], "total": len(records),
            "met": sum(r["status"] in ("compliant", "not_applicable") for r in records), "steps": done}


@router.get("/readiness")
def readiness(ctx: Ctx = require("assessments")):
    f = T.frameworks
    framework = one(ctx.conn, select(f).where(f.c.key == CPCSC_KEY, f.c.org_id.is_(None)))
    baseline = framework and one(ctx.conn, select(T.baselines).where(T.baselines.c.framework_id == framework["id"]))
    systems = [] if not framework else rows(ctx.conn, select(T.systems).where(
        T.systems.c.framework_id == framework["id"], T.systems.c.id.in_(ctx.visible_systems()))
        .order_by(T.systems.c.name))
    return {k: CPCSC[k] for k in ("levels", "overview_url", "level1_url", "retrieved_on")} | {
        "framework_id": framework and framework["id"], "baseline_id": baseline and baseline["id"],
        "systems": [steps(ctx, s) for s in systems]}
