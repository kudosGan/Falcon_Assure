"""Dashboard, search, table and dashboard exports, saved report templates."""
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..auth import Ctx, require
from ..db import T, add, get, remove, rows
from ..services import compliance, documents, search
from .systems import assessment_rows, pdf_response, system_view
from .work import plan_view, restricted, risk_dashboard, risk_rows

router = APIRouter(prefix="/api")


@router.get("/dashboard")
def dashboard(ctx: Ctx = require("systems")):
    systems = [system_view(ctx, s) for s in rows(
        ctx.conn, select(T.systems).where(T.systems.c.id.in_(ctx.visible_systems())).order_by(T.systems.c.name))]
    totals = compliance.counts(ctx.conn, T.assessments.c.system_id.in_(ctx.visible_systems()))
    scope = sum(totals.values()) - totals["not_applicable"]
    trend = []
    if ctx.is_org_admin or not restricted(ctx):
        since = date.today() - timedelta(days=90)
        trend = [{"day": str(s["day"]), **s["data"]["compliance"]} for s in rows(
            ctx.conn, select(T.snapshots).where(T.snapshots.c.day >= since).order_by(T.snapshots.c.day))]
    return {"totals": totals, "posture": round(100 * totals["compliant"] / scope) if scope else 0,
            "trend": trend, "systems": systems}


@router.get("/search")
def global_search(q: str, ctx: Ctx = require("systems")):
    return [{k: hit[k] for k in ("source_type", "source_id", "label")} | {"snippet": hit["content"][:240]}
            for hit in search.find(ctx, q, 20)]


# ---------- table exports and report templates ----------

DATASETS = {
    "systems": ("systems", ["name", "framework", "profile", "owner", "stage", "compliant", "deficient",
                            "incomplete"]),
    "assessments": ("assessments", ["system", "control_id", "title", "status", "maturity", "target_maturity",
                                    "priority", "owner", "review_state", "evidence_count"]),
    "risks": ("risks", ["title", "system", "likelihood", "impact", "inherent_score", "residual_score",
                        "level", "status", "owner", "treatment"]),
    "tasks": ("plans", ["plan", "title", "assignee", "start_date", "due_date", "status", "is_milestone",
                        "resources"]),
}


def dataset(ctx: Ctx, name: str) -> tuple[list[str], list[dict]]:
    if name not in DATASETS:
        raise HTTPException(404, "Unknown dataset")
    feature, fields = DATASETS[name]
    if not ctx.can(feature, "read"):
        raise HTTPException(403, f"You do not have permission to read {feature}")
    visible = select(T.systems).where(T.systems.c.id.in_(ctx.visible_systems())).order_by(T.systems.c.name)
    if name == "systems":
        views = [system_view(ctx, s) for s in rows(ctx.conn, visible)]
        records = [v | v["counts"] for v in views]
    elif name == "assessments":
        records = [r | {"system": s["name"]} for s in rows(ctx.conn, visible)
                   for r in assessment_rows(ctx, s["id"])]
    elif name == "risks":
        records = risk_rows(ctx)
    else:
        p = T.plans
        plans = rows(ctx.conn, select(p).where(
            p.c.system_id.is_(None) | p.c.system_id.in_(ctx.visible_systems())))
        records = [t | {"plan": plan["name"]} for plan in plans for t in plan_view(ctx, plan)["tasks"]]
    return fields, records


def render(ctx: Ctx, title: str, fields: list[str], records: list[dict], fmt: str) -> Response:
    ctx.audit("export.table", "report", title, after={"format": fmt, "rows": len(records)})
    if fmt == "csv":
        return Response(documents.to_csv(fields, records), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{title}.csv"'})
    if fmt != "pdf":
        raise HTTPException(422, "Format must be csv or pdf")
    body = [["" if r.get(f) is None else r.get(f) for f in fields] for r in records]
    table = documents.table([f.replace("_", " ").title() for f in fields], body)
    return pdf_response(documents.pdf(title.replace("-", " ").title(), [table], wide=True), f"{title}.pdf")


@router.get("/export/{name}.{fmt}")
def export(name: str, fmt: str, ctx: Ctx = require("reports")):
    fields, records = dataset(ctx, name)
    return render(ctx, name, fields, records, fmt)


@router.get("/dashboard.pdf")
def dashboard_pdf(ctx: Ctx = require("reports")):
    data = dashboard(ctx)
    blocks = [f"Overall posture: {data['posture']}% of applicable controls compliant.", "# Systems",
              documents.table(["System", "Stage", "Compliant", "Deficient", "Incomplete"], [
                  [s["name"], s["stage"], s["counts"]["compliant"], s["counts"]["deficient"],
                   s["counts"]["incomplete"]] for s in data["systems"]])]
    if ctx.can("risks", "read"):
        risk = risk_dashboard(ctx)
        blocks += ["# Risk", f"Cumulative residual score {risk['score']} of a possible {risk['max_score']}.",
                   documents.table(["Top risk", "Level", "Score", "Status"], [
                       [r["title"], r["level"], r["residual_score"], r["status"]] for r in risk["top"]])]
    ctx.audit("export.dashboard", "report", "dashboard")
    return pdf_response(documents.pdf(f"{ctx.org['name']} - Compliance posture", blocks), "dashboard.pdf")


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    dataset: str
    fields: list[str] = Field(min_length=1)
    filters: dict[str, str] = {}


@router.get("/report-datasets")
def report_datasets(ctx: Ctx = require("reports")):
    return {name: fields for name, (feature, fields) in DATASETS.items() if ctx.can(feature, "read")}


@router.get("/report-templates")
def list_templates(ctx: Ctx = require("reports")):
    return rows(ctx.conn, select(T.report_templates).order_by(T.report_templates.c.name))


@router.post("/report-templates", status_code=201)
def create_template(body: TemplateIn, ctx: Ctx = require("reports", "create")):
    allowed = DATASETS.get(body.dataset, ("", []))[1]
    if not set(body.fields) <= set(allowed) or not set(body.filters) <= set(allowed):
        raise HTTPException(422, "Unknown dataset or field")
    return add(ctx.conn, T.report_templates, org_id=ctx.org_id, **body.model_dump())


@router.delete("/report-templates/{template_id}", status_code=204)
def delete_template(template_id: int, ctx: Ctx = require("reports", "delete")):
    ctx.row(T.report_templates, template_id, "Template")
    remove(ctx.conn, T.report_templates, template_id)


@router.get("/report-templates/{template_id}/run.{fmt}")
def run_template(template_id: int, fmt: str, ctx: Ctx = require("reports")):
    template = ctx.row(T.report_templates, template_id, "Template")
    _, records = dataset(ctx, template["dataset"])
    for field, wanted in template["filters"].items():
        records = [r for r in records if wanted.lower() in str(r.get(field, "")).lower()]
    return render(ctx, f"report-{template_id}", template["fields"], records, fmt)
