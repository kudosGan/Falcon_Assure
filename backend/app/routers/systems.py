"""Systems, control selection, assessments, evidence, inheritance and authorization."""
import hashlib
from datetime import date

from fastapi import APIRouter, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from ..auth import Ctx, require
from ..db import T, add, change, get, one, remove, rows
from ..services import compliance, documents, search
from ..services.files import check_upload, extract_text, storage

router = APIRouter(prefix="/api")
STAGES = ["scope", "assess", "review", "authorize", "authorized"]


def names(ctx: Ctx) -> dict:
    return {r[0]: r[1] for r in ctx.conn.execute(select(T.users.c.id, T.users.c.name))}


def assessment_rows(ctx: Ctx, system_id: int) -> list[dict]:
    a, c, s = T.assessments, T.controls, T.systems.alias("source")
    evidence = (select(func.count()).where(T.evidence.c.assessment_id == a.c.id)
                .correlate(a).scalar_subquery())
    query = (select(a, c.c.control_id, c.c.title, c.c.family, s.c.name.label("inherited_from_name"),
                    evidence.label("evidence_count"))
             .join(c, c.c.id == a.c.control_pk).join(s, s.c.id == a.c.inherited_from, isouter=True)
             .where(a.c.system_id == system_id).order_by(c.c.sort))
    users = names(ctx)
    return [r | {"owner": users.get(r["owner_id"], "")} for r in rows(ctx.conn, query)]


def system_view(ctx: Ctx, system: dict) -> dict:
    framework = get(ctx.conn, T.frameworks, system["framework_id"])
    baseline = system["baseline_id"] and get(ctx.conn, T.baselines, system["baseline_id"])
    return system | {
        "framework": f"{framework['name']} {framework['version']}",
        "profile": baseline["name"] if baseline else "Custom selection",
        "owner": names(ctx).get(system["owner_id"], ""),
        "counts": compliance.counts(ctx.conn, T.assessments.c.system_id == system["id"])}


class SystemIn(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    description: str = ""
    scope: str = ""
    owner_id: int | None = None
    framework_id: int
    baseline_id: int | None = None
    attributes: list[str] = []
    is_common_service: bool = False


class SystemPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = None
    scope: str | None = None
    owner_id: int | None = None
    attributes: list[str] | None = None
    is_common_service: bool | None = None


def check_refs(ctx: Ctx, owner_id=None, framework_id=None, baseline_id=None):
    if owner_id:
        ctx.row(T.users, owner_id, "Owner")
    if framework_id:
        ctx.row(T.frameworks, framework_id, "Framework")
    if baseline_id and ctx.row(T.baselines, baseline_id, "Baseline")["framework_id"] != framework_id:
        raise HTTPException(422, "That baseline belongs to another framework")


def baseline_members(ctx: Ctx, baseline_id: int) -> list[int]:
    b = T.baseline_controls
    return [r[0] for r in ctx.conn.execute(select(b.c.control_pk).where(b.c.baseline_id == baseline_id))]


@router.get("/systems")
def list_systems(ctx: Ctx = require("systems")):
    s = T.systems
    found = rows(ctx.conn, select(s).where(s.c.id.in_(ctx.visible_systems())).order_by(s.c.name))
    return [system_view(ctx, x) for x in found]


@router.post("/systems", status_code=201)
def create_system(body: SystemIn, ctx: Ctx = require("systems", "create")):
    check_refs(ctx, body.owner_id, body.framework_id, body.baseline_id)
    system = add(ctx.conn, T.systems, org_id=ctx.org_id, **body.model_dump())
    if body.baseline_id:
        compliance.create_assessments(ctx.conn, ctx.org_id, system, baseline_members(ctx, body.baseline_id))
    search.index(ctx.conn, ctx.org_id, "system", system["id"], system["name"],
                 f"{system['name']}. {system['description']} {system['scope']}", system["id"])
    ctx.audit("system.create", "system", system["id"], after=system)
    return system_view(ctx, system)


@router.get("/systems/{system_id}")
def read_system(system_id: int, ctx: Ctx = require("systems")):
    return system_view(ctx, ctx.system(system_id))


@router.patch("/systems/{system_id}")
def edit_system(system_id: int, body: SystemPatch, ctx: Ctx = require("systems", "edit")):
    before = ctx.system(system_id)
    values = body.model_dump(exclude_unset=True, exclude_none=True)
    check_refs(ctx, values.get("owner_id"))
    after = change(ctx.conn, T.systems, system_id, **values) if values else before
    search.index(ctx.conn, ctx.org_id, "system", system_id, after["name"],
                 f"{after['name']}. {after['description']} {after['scope']}", system_id)
    ctx.audit("system.edit", "system", system_id, before, after)
    return system_view(ctx, after)


@router.delete("/systems/{system_id}", status_code=204)
def delete_system(system_id: int, ctx: Ctx = require("systems", "delete")):
    before = ctx.system(system_id)
    try:
        with ctx.conn.begin_nested():
            remove(ctx.conn, T.systems, system_id)
    except IntegrityError:
        raise HTTPException(409, "Other systems inherit from this service, or tasks still link to it")
    search.drop(ctx.conn, "system", system_id)
    compliance.take_snapshot(ctx.conn, ctx.org_id)
    ctx.audit("system.delete", "system", system_id, before)


class Selection(BaseModel):
    baseline_id: int | None = None
    control_ids: list[str] = []


@router.post("/systems/{system_id}/controls")
def select_controls(system_id: int, body: Selection, ctx: Ctx = require("systems", "edit")):
    system = ctx.system(system_id)
    pks = []
    if body.baseline_id:
        check_refs(ctx, framework_id=system["framework_id"], baseline_id=body.baseline_id)
        pks = baseline_members(ctx, body.baseline_id)
    if body.control_ids:
        c = T.controls
        found = dict(ctx.conn.execute(select(c.c.control_id, c.c.id).where(
            c.c.framework_id == system["framework_id"], c.c.control_id.in_(body.control_ids))).all())
        unknown = set(body.control_ids) - set(found)
        if unknown:
            raise HTTPException(422, f"Unknown control IDs: {', '.join(sorted(unknown))}")
        pks += found.values()
    added = compliance.create_assessments(ctx.conn, ctx.org_id, system, pks)
    ctx.audit("system.select_controls", "system", system_id, after={"added": added})
    return {"added": added}


@router.get("/systems/{system_id}/assessments")
def list_assessments(system_id: int, ctx: Ctx = require("assessments")):
    ctx.system(system_id)
    return assessment_rows(ctx, system_id)


@router.get("/assessments/{assessment_id}")
def read_assessment(assessment_id: int, ctx: Ctx = require("assessments")):
    a = ctx.row(T.assessments, assessment_id, "Assessment")
    system = ctx.system(a["system_id"])
    siblings = assessment_rows(ctx, system["id"])
    at = next(i for i, r in enumerate(siblings) if r["id"] == assessment_id)
    users = names(ctx)

    def child(table, order):
        return rows(ctx.conn, select(table).where(table.c.assessment_id == assessment_id).order_by(order))

    evidence = [{k: v for k, v in e.items() if k not in ("text_content", "storage_key")}
                | {"uploaded_by_name": users.get(e["uploaded_by"], "")}
                for e in child(T.evidence, T.evidence.c.id)]
    return siblings[at] | {
        "system": {"id": system["id"], "name": system["name"], "profile": system_view(ctx, system)["profile"]},
        "control": get(ctx.conn, T.controls, a["control_pk"]),
        "previous_id": siblings[at - 1]["id"] if at else None,
        "next_id": siblings[at + 1]["id"] if at + 1 < len(siblings) else None,
        "gap": None if a["maturity"] is None else a["target_maturity"] - a["maturity"],
        "evidence": evidence,
        "comments": [c | {"user": users.get(c["user_id"], "")} for c in child(T.comments, T.comments.c.id)],
        "history": [h | {"user": users.get(h["user_id"], "")}
                    for h in child(T.assessment_history, T.assessment_history.c.id.desc())]}


class AssessmentPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(incomplete|compliant|deficient|not_applicable)$")
    maturity: int | None = Field(default=None, ge=0, le=5)
    target_maturity: int | None = Field(default=None, ge=0, le=5)
    priority: bool | None = None
    owner_id: int | None = None
    statement: str | None = Field(default=None, max_length=20000)


def editable(ctx: Ctx, assessment_id: int) -> dict:
    a = ctx.row(T.assessments, assessment_id, "Assessment")
    if a["inherited_from"]:
        raise HTTPException(409, "This control is inherited. Change it on the shared service.")
    return a


@router.patch("/assessments/{assessment_id}")
def edit_assessment(assessment_id: int, body: AssessmentPatch, ctx: Ctx = require("assessments", "edit")):
    before = editable(ctx, assessment_id)
    values = body.model_dump(exclude_unset=True)
    values = {k: v for k, v in values.items() if v is not None or k in ("maturity", "owner_id")}
    check_refs(ctx, values.get("owner_id"))
    merged = before | values
    if merged["status"] in ("compliant", "not_applicable") and not merged["statement"].strip():
        raise HTTPException(422, "Write an implementation statement (or justification) first")
    # Any real change to an approved or submitted assessment needs a new review.
    if any(before[k] != merged[k] for k in ("status", "maturity", "statement")):
        values |= {"review_state": "draft", "approved_by": None, "approved_at": None}
    after = change(ctx.conn, T.assessments, assessment_id, **values, updated_at=func.now())
    compliance.assessment_changed(ctx.conn, before, after, ctx.user["id"])
    search.index_assessment(ctx.conn, after)
    ctx.audit("assessment.edit", "assessment", assessment_id, before, after)
    return after


def review_step(ctx: Ctx, assessment_id: int, expected: str, values: dict, action: str) -> dict:
    before = editable(ctx, assessment_id)
    if before["review_state"] != expected:
        raise HTTPException(409, f"The assessment must be in state '{expected}'")
    after = change(ctx.conn, T.assessments, assessment_id, **values, updated_at=func.now())
    compliance.assessment_changed(ctx.conn, before, after, ctx.user["id"])
    ctx.audit(action, "assessment", assessment_id, before, after)
    return after


@router.post("/assessments/{assessment_id}/submit")
def submit(assessment_id: int, ctx: Ctx = require("assessments", "edit")):
    if editable(ctx, assessment_id)["status"] == "incomplete":
        raise HTTPException(422, "Assess the control before submitting it")
    return review_step(ctx, assessment_id, "draft", {"review_state": "in_review"}, "assessment.submit")


# Approving needs assessments:create, which Control Owners do not have.
@router.post("/assessments/{assessment_id}/approve")
def approve(assessment_id: int, ctx: Ctx = require("assessments", "create")):
    a = editable(ctx, assessment_id)
    if ctx.org["workflow"]["separation_of_duties"] and a["owner_id"] == ctx.user["id"]:
        raise HTTPException(403, "Separation of duties: another person must approve your own control")
    return review_step(ctx, assessment_id, "in_review",
                       {"review_state": "approved", "approved_by": ctx.user["id"], "approved_at": func.now()},
                       "assessment.approve")


@router.post("/assessments/{assessment_id}/reject")
def reject(assessment_id: int, ctx: Ctx = require("assessments", "create")):
    after = review_step(ctx, assessment_id, "in_review", {"review_state": "draft"}, "assessment.reject")
    compliance.notify(ctx.conn, ctx.org_id, after["owner_id"], "An assessment was returned to you",
                      f"/app/assessments/{assessment_id}")
    return after


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


@router.post("/assessments/{assessment_id}/comments", status_code=201)
def comment(assessment_id: int, body: CommentIn, ctx: Ctx = require("assessments", "edit")):
    ctx.row(T.assessments, assessment_id, "Assessment")
    return add(ctx.conn, T.comments, org_id=ctx.org_id, assessment_id=assessment_id,
               user_id=ctx.user["id"], body=body.body)


# ---------- evidence ----------

def store_evidence(conn, org_id: int, assessment: dict, filename: str, data: bytes, user_id: int) -> dict:
    name, content_type = check_upload(filename, data)
    row = add(conn, T.evidence, org_id=org_id, assessment_id=assessment["id"], filename=name,
              content_type=content_type, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
              storage_key=storage.save(org_id, data), text_content=extract_text(name, data), uploaded_by=user_id)
    search.index(conn, org_id, "evidence", row["id"], name, row["text_content"] or name, assessment["system_id"])
    return row


@router.post("/assessments/{assessment_id}/evidence", status_code=201)
def upload_evidence(assessment_id: int, file: UploadFile = File(), ctx: Ctx = require("evidence", "create")):
    a = editable(ctx, assessment_id)
    data = file.file.read(11 * 1024 * 1024)
    row = store_evidence(ctx.conn, ctx.org_id, a, file.filename or "file", data, ctx.user["id"])
    ctx.audit("evidence.upload", "evidence", row["id"],
              after={"filename": row["filename"], "sha256": row["sha256"], "assessment_id": assessment_id})
    return {k: row[k] for k in ("id", "filename", "size", "sha256")}


def find_evidence(ctx: Ctx, evidence_id: int) -> tuple[dict, dict]:
    e = ctx.row(T.evidence, evidence_id, "Evidence")
    return e, ctx.row(T.assessments, e["assessment_id"], "Evidence")


@router.get("/evidence/{evidence_id}/download")
def download_evidence(evidence_id: int, ctx: Ctx = require("evidence")):
    e, _ = find_evidence(ctx, evidence_id)
    ctx.audit("evidence.download", "evidence", evidence_id)
    return Response(storage.load(e["storage_key"]), media_type=e["content_type"], headers={
        "Content-Disposition": f'attachment; filename="{e["filename"]}"', "X-Content-Type-Options": "nosniff"})


@router.delete("/evidence/{evidence_id}", status_code=204)
def delete_evidence(evidence_id: int, ctx: Ctx = require("evidence", "delete")):
    e, a = find_evidence(ctx, evidence_id)
    remove(ctx.conn, T.evidence, evidence_id)
    search.drop(ctx.conn, "evidence", evidence_id)
    others = one(ctx.conn, select(T.evidence.c.id).where(T.evidence.c.storage_key == e["storage_key"]))
    if not others:  # a migrated system may share the same file
        storage.delete(e["storage_key"])
    remaining = one(ctx.conn, select(T.evidence.c.id).where(T.evidence.c.assessment_id == a["id"]))
    # Continuous status: compliance that rested on removed evidence is no longer proven.
    if not remaining and a["status"] == "compliant":
        after = change(ctx.conn, T.assessments, a["id"], status="incomplete", review_state="draft",
                       approved_by=None, approved_at=None, updated_at=func.now())
        compliance.assessment_changed(ctx.conn, a, after, ctx.user["id"])
        compliance.notify(ctx.conn, ctx.org_id, a["owner_id"], "A control lost its last evidence",
                          f"/app/assessments/{a['id']}")
    ctx.audit("evidence.delete", "evidence", evidence_id, {"filename": e["filename"]})


# ---------- common services ----------

class Inherit(BaseModel):
    service_id: int


@router.post("/systems/{system_id}/inherit")
def inherit(system_id: int, body: Inherit, ctx: Ctx = require("systems", "edit")):
    system, service = ctx.system(system_id), ctx.system(body.service_id)
    if not service["is_common_service"] or service["id"] == system_id or system["is_common_service"]:
        raise HTTPException(422, "Inherit from a shared service into an ordinary system")
    done = compliance.inherit(ctx.conn, system, service, ctx.user["id"])
    ctx.audit("system.inherit", "system", system_id, after={"service_id": body.service_id, "controls": done})
    return {"inherited": done}


# ---------- authorization lifecycle ----------

def blockers(ctx: Ctx, system: dict) -> list[str]:
    """Why the system cannot move to its next stage (gates follow the org workflow settings)."""
    found, stage, flow = [], system["stage"], ctx.org["workflow"]
    records = assessment_rows(ctx, system["id"])
    if stage == "scope":
        if not system["scope"].strip():
            found.append("Describe the scope")
        if not system["owner_id"]:
            found.append("Assign an owner")
        if not records:
            found.append("Select controls")
    elif stage == "assess" and flow["require_all_assessed"]:
        n = sum(r["status"] == "incomplete" for r in records)
        if n:
            found.append(f"{n} controls are still incomplete")
    elif stage in ("review", "authorize") and flow["require_all_approved"]:
        n = sum(r["review_state"] != "approved" for r in records)
        if n:
            found.append(f"{n} controls are not approved")
    return found


@router.get("/systems/{system_id}/workflow")
def workflow(system_id: int, ctx: Ctx = require("systems")):
    system = ctx.system(system_id)
    return {"stages": STAGES, "stage": system["stage"],
            "blockers": blockers(ctx, system) if system["stage"] != "authorized" else []}


@router.post("/systems/{system_id}/advance")
def advance(system_id: int, ctx: Ctx = require("systems", "edit")):
    system = ctx.system(system_id)
    if system["stage"] == "authorized":
        raise HTTPException(409, "Already authorized")
    problems = blockers(ctx, system)
    if problems:
        raise HTTPException(422, "; ".join(problems))
    stage = STAGES[STAGES.index(system["stage"]) + 1]
    values = {"stage": stage}
    if stage == "authorized":
        values |= {"authorized_by": ctx.user["id"], "authorized_at": func.now()}
    after = change(ctx.conn, T.systems, system_id, **values)
    ctx.audit("system.authorize" if stage == "authorized" else "system.advance", "system", system_id,
              {"stage": system["stage"]}, {"stage": stage})
    return system_view(ctx, after)


@router.post("/systems/{system_id}/reopen")
def reopen(system_id: int, ctx: Ctx = require("systems", "edit")):
    system = ctx.system(system_id)
    after = change(ctx.conn, T.systems, system_id, stage="assess", authorized_by=None, authorized_at=None)
    ctx.audit("system.reopen", "system", system_id, {"stage": system["stage"]}, {"stage": "assess"})
    return system_view(ctx, after)


# ---------- move to another framework ----------

class Migrate(BaseModel):
    framework_id: int
    name: str = Field(min_length=1, max_length=150)


@router.post("/systems/{system_id}/migrate", status_code=201)
def migrate(system_id: int, body: Migrate, ctx: Ctx = require("systems", "create")):
    """Copy assessments and evidence across mappings into a new system and report the gaps.

    Only an 'equivalent' mapping carries the status over; anything looser carries the
    text and evidence but leaves the control incomplete for a person to judge.
    """
    old = ctx.system(system_id)
    check_refs(ctx, framework_id=body.framework_id)
    c, m = T.controls, T.mappings
    targets = rows(ctx.conn, select(c).where(c.c.framework_id == body.framework_id, c.c.withdrawn.is_(False))
                   .order_by(c.c.sort))
    ids = [t["id"] for t in targets]
    old_rows = {a["control_pk"]: a for a in rows(ctx.conn, select(T.assessments)
                                                  .where(T.assessments.c.system_id == system_id))}
    links: dict[int, list[tuple[dict, str]]] = {}
    for mapping in rows(ctx.conn, select(m)):
        for source, target in ((mapping["source_control"], mapping["target_control"]),
                               (mapping["target_control"], mapping["source_control"])):
            if source in old_rows and target in ids:
                links.setdefault(target, []).append((old_rows[source], mapping["relation"]))
    if not links:
        raise HTTPException(422, "No mappings connect this system's controls to that framework. "
                                 "Import a mapping file first.")
    new = add(ctx.conn, T.systems, org_id=ctx.org_id, name=body.name, description=old["description"],
              scope=old["scope"], owner_id=old["owner_id"], framework_id=body.framework_id,
              attributes=old["attributes"])
    compliance.create_assessments(ctx.conn, ctx.org_id, new, ids)
    fresh = {a["control_pk"]: a for a in rows(ctx.conn, select(T.assessments)
                                               .where(T.assessments.c.system_id == new["id"]))}
    carried = 0
    for pk, sources in links.items():
        target = fresh[pk]
        exact = [a for a, relation in sources if relation == "equivalent"]
        best = exact[0] if exact else sources[0][0]
        ctx.conn.execute(update(T.assessments).where(T.assessments.c.id == target["id"]).values(
            statement="\n\n".join(dict.fromkeys(a["statement"] for a, _ in sources if a["statement"])),
            status=best["status"] if exact else "incomplete", maturity=best["maturity"] if exact else None,
            updated_at=func.now()))
        for source, _ in sources:
            for e in rows(ctx.conn, select(T.evidence).where(T.evidence.c.assessment_id == source["id"])):
                e.pop("id")
                add(ctx.conn, T.evidence, **{**e, "assessment_id": target["id"]})
                carried += 1
    compliance.take_snapshot(ctx.conn, ctx.org_id)
    gaps = [{"control_id": t["control_id"], "title": t["title"]} for t in targets if t["id"] not in links]
    ctx.audit("system.migrate", "system", new["id"], {"from": system_id},
              {"mapped": len(links), "gaps": len(gaps), "evidence": carried})
    return {"system_id": new["id"], "mapped": len(links), "evidence_carried": carried, "gaps": gaps}


# ---------- documents ----------

def pdf_response(data: bytes, filename: str) -> Response:
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def header_table(ctx: Ctx, view: dict):
    return documents.table(["Field", "Value"], [
        ["Organization", ctx.org["name"]], ["System", view["name"]], ["Description", view["description"]],
        ["Scope", view["scope"]], ["Framework", view["framework"]], ["Profile", view["profile"]],
        ["System owner", view["owner"]], ["Stage", view["stage"]], ["Generated", str(date.today())]], [120, 350])


@router.get("/systems/{system_id}/report.pdf")
def assessment_report(system_id: int, ctx: Ctx = require("reports")):
    view = system_view(ctx, ctx.system(system_id))
    records = assessment_rows(ctx, system_id)
    counts = view["counts"]
    users = names(ctx)
    blocks = [header_table(ctx, view), "# Summary",
              documents.table(["Compliant", "Deficient", "Incomplete", "Not applicable"],
                              [[counts[k] for k in compliance.STATUSES]]),
              "# Control results",
              documents.table(["Control", "Title", "Status", "Maturity / target", "Review", "Evidence"], [
                  [r["control_id"], r["title"], r["status"],
                   f"{'-' if r['maturity'] is None else r['maturity']} / {r['target_maturity']}",
                   r["review_state"], r["evidence_count"]] for r in records],
                  [55, 170, 75, 70, 60, 50])]
    if ctx.org["is_demo"]:
        blocks.insert(0, "DEMO DATA - not a real assessment.")
    if view["authorized_at"]:
        blocks.append(f"Authorization recorded in {ctx.org['name']} by "
                      f"{users.get(view['authorized_by'], '')} on {view['authorized_at']:%Y-%m-%d}.")
    blocks += ["# Signatures", documents.table(["Role", "Name", "Signature", "Date"], [
        ["System owner", view["owner"], "", ""], ["Security assessor", "", "", ""],
        ["Authorizing official", "", "", ""]], [130, 140, 140, 70])]
    ctx.audit("export.assessment_report", "system", system_id)
    return pdf_response(documents.pdf(f"Security Assessment Report: {view['name']}", blocks),
                        f"assessment-report-{system_id}.pdf")


@router.get("/systems/{system_id}/ssp.pdf")
def security_plan(system_id: int, ctx: Ctx = require("reports")):
    view = system_view(ctx, ctx.system(system_id))
    blocks = [header_table(ctx, view), "# Control implementation"]
    for r in assessment_rows(ctx, system_id):
        control = get(ctx.conn, T.controls, r["control_pk"])
        source = f" (inherited from {r['inherited_from_name']})" if r["inherited_from"] else ""
        blocks += [f"# {r['control_id']} {r['title']}", control["statement"],
                   f"Status: {r['status']}{source}. Responsible: {r['owner'] or 'unassigned'}.",
                   f"Implementation: {r['statement'] or 'Not yet documented.'}"]
    ctx.audit("export.ssp", "system", system_id)
    return pdf_response(documents.pdf(f"System Security Plan: {view['name']}", blocks), f"ssp-{system_id}.pdf")


@router.get("/systems/{system_id}/poam.csv")
def plan_of_action(system_id: int, ctx: Ctx = require("reports")):
    ctx.system(system_id)
    tasks = rows(ctx.conn, select(T.tasks).where(T.tasks.c.assessment_id.is_not(None)))
    users = names(ctx)
    records = []
    for r in assessment_rows(ctx, system_id):
        if r["status"] in ("compliant", "not_applicable"):
            continue
        linked = [t for t in tasks if t["assessment_id"] == r["id"]] or [None]
        for t in linked:
            records.append({
                "control_id": r["control_id"], "title": r["title"], "status": r["status"],
                "weakness": r["statement"], "action": t["title"] if t else "",
                "responsible": users.get(t["assignee_id"], "") if t else r["owner"],
                "due_date": t["due_date"] if t else "", "progress": t["status"] if t else "not planned",
                "resources": t["resources"] if t else ""})
    ctx.audit("export.poam", "system", system_id)
    fields = ["control_id", "title", "status", "weakness", "action", "responsible", "due_date",
              "progress", "resources"]
    return Response(documents.to_csv(fields, records), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="poam-{system_id}.csv"'})
