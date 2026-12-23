"""AI features. Every answer is stored as a draft; only a person can apply it."""
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import desc, func, or_, select

from ..auth import Ctx, require
from ..db import T, add, change, get, rows
from ..services import ai, compliance, search
from .systems import assessment_rows, editable
from .work import RiskIn, TaskIn, add_version, check_links, save_risk, set_controls

router = APIRouter(prefix="/api/ai")


def used_this_month(ctx: Ctx) -> int:
    d = T.ai_drafts
    return ctx.conn.execute(select(func.coalesce(func.sum(d.c.tokens_in + d.c.tokens_out), 0))
                            .where(d.c.at >= func.date_trunc("month", func.now()))).scalar()


def generate(ctx: Ctx, feature: str, instruction: str, material: str, target: dict) -> dict:
    if not ctx.org["ai_enabled"]:
        raise HTTPException(403, "AI features are turned off for this organization")
    if used_this_month(ctx) >= ctx.org["ai_token_limit"]:
        raise HTTPException(429, "This month's AI token limit has been reached")
    try:
        result = ai.provider_for(ctx.org).run(feature, instruction, material, ctx.user["language"])
    except ai.AIError as error:
        raise HTTPException(502, str(error))
    draft = add(ctx.conn, T.ai_drafts, org_id=ctx.org_id, user_id=ctx.user["id"], feature=feature,
                provider=result.provider, model=result.model, prompt_version=ai.PROMPT_VERSION,
                target=target, output=result.output, tokens_in=result.tokens_in, tokens_out=result.tokens_out)
    ctx.audit(f"ai.{feature}", "ai_draft", draft["id"],
              after={"provider": result.provider, "model": result.model, **target})
    return draft


def control_block(ctx: Ctx, control_pk: int) -> str:
    c = get(ctx.conn, T.controls, control_pk)
    return f"CONTROL {c['control_id']}: {c['title']}\n{c['statement'][:3000]}"


def open_controls(ctx: Ctx, system_id: int, statuses: tuple) -> list[dict]:
    return [r for r in assessment_rows(ctx, system_id) if r["status"] in statuses]


@router.get("/status")
def status(ctx: Ctx = require("ai")):
    return ai.describe(ctx.org) | {"tokens_used": used_this_month(ctx), "token_limit": ctx.org["ai_token_limit"]}


@router.get("/drafts")
def drafts(ctx: Ctx = require("ai")):
    d = T.ai_drafts
    query = select(d).order_by(desc(d.c.id)).limit(100)
    # Drafts can quote records, so ordinary users only see their own.
    if not ctx.is_org_admin:
        query = query.where(d.c.user_id == ctx.user["id"])
    return rows(ctx.conn, query)


class Target(BaseModel):
    assessment_id: int | None = None
    evidence_id: int | None = None
    system_id: int | None = None
    control_pks: list[int] = []
    source_framework: int | None = None
    target_framework: int | None = None
    family: str = ""


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=2000)


def assessment_context(ctx: Ctx, assessment_id: int) -> tuple[dict, str]:
    a = ctx.row(T.assessments, assessment_id, "Assessment")
    system = ctx.system(a["system_id"])
    return a, (f"{control_block(ctx, a['control_pk'])}\n\nSYSTEM {system['name']}\n{system['description']}\n"
               f"Scope: {system['scope']}\nCurrent statement: {a['statement'] or '(none)'}")


@router.post("/draft-statement")
def draft_statement(body: Target, ctx: Ctx = require("ai", "create")):
    a, material = assessment_context(ctx, body.assessment_id or 0)
    return generate(ctx, "draft_statement",
                    "Draft a control implementation statement for this system. Mark anything you would need "
                    "to know as [to confirm].", material, {"assessment_id": a["id"]})


@router.post("/review-evidence")
def review_evidence(body: Target, ctx: Ctx = require("ai", "create")):
    e = ctx.row(T.evidence, body.evidence_id or 0, "Evidence")
    if not ctx.can("evidence", "read"):
        raise HTTPException(403, "You do not have permission to read evidence")
    _, material = assessment_context(ctx, e["assessment_id"])
    text = e["text_content"] or "(no text could be extracted from this file)"
    return generate(ctx, "review_evidence",
                    "Review the evidence against the control: what it supports, with page or section "
                    "references, and what is missing.",
                    f"{material}\n\nEVIDENCE FILE {e['filename']}\n{text[:40000]}",
                    {"evidence_id": e["id"], "assessment_id": e["assessment_id"]})


@router.post("/gap-analysis")
def gap_analysis(body: Target, ctx: Ctx = require("ai", "create")):
    system = ctx.system(body.system_id or 0)
    gaps = open_controls(ctx, system["id"], ("deficient", "incomplete"))
    gaps.sort(key=lambda r: (not r["priority"], r["status"] != "deficient"))
    if not gaps:
        raise HTTPException(422, "This system has no deficient or incomplete controls")
    material = "\n".join(f"CONTROL {r['control_id']}: {r['title']} [{r['status']}] {r['statement'][:300]}"
                         for r in gaps[:60])
    return generate(ctx, "gap_analysis", "Propose prioritized remediation tasks for these gaps.",
                    f"SYSTEM {system['name']}: {system['description']}\n{material}", {"system_id": system["id"]})


@router.post("/suggest-risks")
def suggest_risks(body: Target, ctx: Ctx = require("ai", "create")):
    system = ctx.system(body.system_id or 0)
    weak = open_controls(ctx, system["id"], ("deficient",)) or open_controls(ctx, system["id"], ("incomplete",))
    if not weak:
        raise HTTPException(422, "This system has no weak controls")
    material = "\n".join(f"CONTROL {r['control_id']}: {r['title']} [{r['status']}] {r['statement'][:300]}"
                         for r in weak[:40])
    return generate(ctx, "suggest_risks",
                    "Suggest risks that follow from these weak controls. Likelihood and impact are 1 to 5.",
                    f"SYSTEM {system['name']}: {system['description']}\n{material}", {"system_id": system["id"]})


@router.post("/draft-policy")
def draft_policy(body: Target, ctx: Ctx = require("ai", "create")):
    if not body.control_pks:
        raise HTTPException(422, "Select at least one control")
    blocks = []
    for pk in body.control_pks[:30]:
        ctx.row(T.controls, pk, "Control")
        blocks.append(control_block(ctx, pk))
    return generate(ctx, "draft_policy", "Draft an organizational policy that addresses these controls.",
                    "\n\n".join(blocks), {"control_pks": body.control_pks})


@router.post("/chat")
def chat(body: Question, ctx: Ctx = require("ai", "create")):
    sources = search.find(ctx, body.question, 8)
    words = [w for w in body.question.split() if len(w) > 2]
    c = T.controls
    matches = []
    if words and ctx.can("frameworks", "read"):
        matches = rows(ctx.conn, select(c).where(or_(*[c.c.control_id.ilike(w.strip("?,.")) for w in words]))
                       .limit(5))
    material = "\n".join([f"[{s['label']}] {s['content']}" for s in sources] +
                         [f"[{m['control_id']} (catalog)] {m['title']}: {m['statement'][:1500]}" for m in matches])
    labels = [s["label"] for s in sources] + [f"{m['control_id']} (catalog)" for m in matches]
    draft = generate(ctx, "chat",
                     f"Answer the question using only the records below, citing their bracketed labels. "
                     f"If they do not answer it, say so.\nQuestion: {body.question}",
                     material or "(no matching records)", {"question": body.question})
    # Drop any citation that does not point at something we actually sent.
    output = draft["output"] | {"citations": [x for x in draft["output"].get("citations", []) if x in labels]}
    return change(ctx.conn, T.ai_drafts, draft["id"], output=output)


@router.post("/suggest-mappings")
def suggest_mappings(body: Target, ctx: Ctx = require("ai", "create")):
    c = T.controls
    blocks = []
    for label, framework_id in (("SOURCE", body.source_framework), ("TARGET", body.target_framework)):
        ctx.row(T.frameworks, framework_id or 0, "Framework")
        where = [c.c.framework_id == framework_id, c.c.withdrawn.is_(False)]
        if body.family:
            where.append(c.c.family.ilike(f"{body.family}%"))
        found = rows(ctx.conn, select(c).where(*where).order_by(c.c.sort).limit(60))
        blocks.append(f"{label} CONTROLS\n" + "\n".join(
            f"{r['control_id']}: {r['title']}. {r['statement'][:300]}" for r in found))
    return generate(ctx, "suggest_mappings", "Suggest mappings from source to target controls, using only "
                    "the IDs listed.", "\n\n".join(blocks),
                    {"source_framework": body.source_framework, "target_framework": body.target_framework})


class Decision(BaseModel):
    output: dict | None = None  # the person's edited version; omit to accept as drafted


def open_draft(ctx: Ctx, draft_id: int) -> dict:
    draft = ctx.row(T.ai_drafts, draft_id, "Draft")
    if draft["user_id"] != ctx.user["id"] and not ctx.is_org_admin:
        raise HTTPException(404, "Draft not found")
    if draft["outcome"] != "draft":
        raise HTTPException(409, "This draft was already decided")
    return draft


def need(ctx: Ctx, feature: str, action: str):
    if not ctx.can(feature, action):
        raise HTTPException(403, f"You do not have permission to {action} {feature}")


@router.post("/drafts/{draft_id}/reject")
def reject(draft_id: int, ctx: Ctx = require("ai", "create")):
    open_draft(ctx, draft_id)
    ctx.audit("ai.rejected", "ai_draft", draft_id)
    return change(ctx.conn, T.ai_drafts, draft_id, outcome="rejected")


@router.post("/drafts/{draft_id}/accept")
def accept(draft_id: int, body: Decision, ctx: Ctx = require("ai", "create")):
    draft = open_draft(ctx, draft_id)
    output = body.output if body.output is not None else draft["output"]
    try:
        applied = apply(ctx, draft["feature"], draft["target"], output)
    except (KeyError, TypeError, ValueError, ValidationError):
        raise HTTPException(422, "The edited draft is not in the expected shape")
    outcome = "edited" if output != draft["output"] else "accepted"
    change(ctx.conn, T.ai_drafts, draft_id, outcome=outcome, output=output)
    ctx.audit(f"ai.{outcome}", "ai_draft", draft_id, after=applied)
    return {"outcome": outcome, **applied}


def apply(ctx: Ctx, feature: str, target: dict, output: dict) -> dict:
    """Write an accepted draft. Nothing here can change a control's compliance status."""
    if feature == "draft_statement":
        need(ctx, "assessments", "edit")
        before = editable(ctx, target["assessment_id"])
        ctx.system(before["system_id"])
        after = change(ctx.conn, T.assessments, before["id"], statement=str(output["statement"]),
                       ai_generated=True, review_state="draft", approved_by=None, approved_at=None,
                       updated_at=func.now())
        compliance.assessment_changed(ctx.conn, before, after, ctx.user["id"])
        search.index_assessment(ctx.conn, after)
        return {"assessment_id": before["id"]}
    if feature == "draft_policy":
        need(ctx, "policies", "create")
        policy = add(ctx.conn, T.policies, org_id=ctx.org_id, name=str(output["title"])[:150],
                     owner_id=ctx.user["id"], review_due=date.today() + timedelta(days=365))
        add_version(ctx, policy, str(output["body"]), True)
        set_controls(ctx, policy["id"], target["control_pks"])
        return {"policy_id": policy["id"]}
    if feature == "suggest_risks":
        need(ctx, "risks", "create")
        system = ctx.system(target["system_id"])
        ids = []
        for r in output["risks"]:
            data = RiskIn(title=f"{r['title']}"[:200], description=r["description"], system_id=system["id"],
                          likelihood=r["likelihood"], impact=r["impact"],
                          residual_likelihood=r["likelihood"], residual_impact=r["impact"],
                          owner_id=system["owner_id"])
            risk = add(ctx.conn, T.risks, org_id=ctx.org_id, **data.model_dump())
            save_risk(ctx, risk)
            ids.append(risk["id"])
        return {"risk_ids": ids}
    if feature == "gap_analysis":
        need(ctx, "plans", "create")
        system = ctx.system(target["system_id"])
        check_links(ctx, system["id"])
        by_control = {r["control_id"]: r["id"] for r in assessment_rows(ctx, system["id"])}
        plan = add(ctx.conn, T.plans, org_id=ctx.org_id, system_id=system["id"], owner_id=ctx.user["id"],
                   name=f"Remediation plan - {system['name']}", description="Created from an AI gap analysis.")
        days = {"high": 30, "medium": 60, "low": 90}
        for t in output["tasks"]:
            data = TaskIn(title=f"{t['control_id']}: {t['title']}"[:200], start_date=date.today(),
                          due_date=date.today() + timedelta(days=days.get(t["priority"], 60)),
                          assignee_id=system["owner_id"], assessment_id=by_control.get(t["control_id"]))
            add(ctx.conn, T.tasks, org_id=ctx.org_id, plan_id=plan["id"], **data.model_dump())
        compliance.take_snapshot(ctx.conn, ctx.org_id)
        return {"plan_id": plan["id"]}
    if feature == "suggest_mappings":
        need(ctx, "frameworks", "create")
        def ids(framework_id):
            return dict(ctx.conn.execute(select(T.controls.c.control_id, T.controls.c.id)
                                         .where(T.controls.c.framework_id == framework_id)).all())
        source, targets = ids(target["source_framework"]), ids(target["target_framework"])
        have = {(m["source_control"], m["target_control"]) for m in rows(ctx.conn, select(T.mappings))}
        added = 0
        for m in output["mappings"]:
            pair = source.get(m["source_id"]), targets.get(m["target_id"])
            if None not in pair and pair not in have:
                relation = "equivalent" if m["relation"] == "equivalent" else "related"
                add(ctx.conn, T.mappings, org_id=ctx.org_id, source_control=pair[0], target_control=pair[1],
                    relation=relation, source_note="AI suggestion accepted by a user")
                have.add(pair)
                added += 1
        return {"added": added}
    return {}  # evidence reviews and chat answers are only recorded
