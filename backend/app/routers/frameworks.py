"""Framework catalog, custom frameworks and cross-framework mappings."""
import csv
import io
import json
import re

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from .. import catalog
from ..auth import Ctx, require
from ..catalog import CPCSC_KEY
from ..db import T, add, remove, rows
from ..services.documents import to_csv

router = APIRouter(prefix="/api")


def read_records(upload: UploadFile) -> list[dict]:
    data = upload.file.read(5_000_001)
    if len(data) > 5_000_000:
        raise HTTPException(413, "Import files are limited to 5 MB")
    try:
        text = data.decode("utf-8-sig")
        if (upload.filename or "").lower().endswith(".json"):
            records = json.loads(text)
            records = records.get("controls", []) if isinstance(records, dict) else records
        else:
            records = list(csv.DictReader(io.StringIO(text)))
        return [{str(k).strip(): str(v if v is not None else "").strip() for k, v in r.items()}
                for r in records]
    except (ValueError, AttributeError, csv.Error):
        raise HTTPException(422, "The file is not valid UTF-8 CSV or JSON")


@router.get("/frameworks")
def list_frameworks(ctx: Ctx = require("frameworks")):
    f, c = T.frameworks, T.controls
    found = rows(ctx.conn, select(f, func.count(c.c.id).label("control_count"))
                 .join(c, c.c.framework_id == f.c.id, isouter=True).group_by(f.c.id)
                 # CPCSC Level 1 is a short checklist: it must not be the default catalog in pickers.
                 .order_by(f.c.key == CPCSC_KEY, f.c.id))
    baselines = rows(ctx.conn, select(T.baselines, func.count(T.baseline_controls.c.control_pk).label("size"))
                     .join(T.baseline_controls, T.baseline_controls.c.baseline_id == T.baselines.c.id, isouter=True)
                     .group_by(T.baselines.c.id).order_by(T.baselines.c.id))
    return [fw | {"custom": fw["org_id"] is not None,
                  "baselines": [b for b in baselines if b["framework_id"] == fw["id"]]} for fw in found]


@router.get("/frameworks/{framework_id}/controls")
def list_controls(framework_id: int, q: str = "", family: str = "", offset: int = 0, limit: int = 50,
                  ctx: Ctx = require("frameworks")):
    c = T.controls
    where = [c.c.framework_id == framework_id]
    if q:
        where.append(or_(c.c.control_id.icontains(q, autoescape=True), c.c.title.icontains(q, autoescape=True),
                         c.c.statement.icontains(q, autoescape=True)))
    if family:
        where.append(c.c.family == family)
    total = ctx.conn.execute(select(func.count()).select_from(c).where(*where)).scalar()
    items = rows(ctx.conn, select(c).where(*where).order_by(c.c.sort).offset(max(offset, 0)).limit(min(limit, 500)))
    families = [r[0] for r in ctx.conn.execute(
        select(c.c.family).where(c.c.framework_id == framework_id).group_by(c.c.family)
        .order_by(func.min(c.c.sort)))]
    return {"total": total, "items": items, "families": families}


CSV_FIELDS = ["control_id", "title", "family", "statement", "guidance", "parent_control_id", "withdrawn",
              "baselines", "framework", "version", "source"]


@router.get("/frameworks/{framework_id}/controls.csv")
def export_controls(framework_id: int, ctx: Ctx = require("frameworks")):
    """Every control with all its information. The first columns match the import format."""
    framework = ctx.row(T.frameworks, framework_id, "Framework")
    c, b, m = T.controls, T.baselines, T.baseline_controls
    member: dict[int, list[str]] = {}
    for pk, name in ctx.conn.execute(select(m.c.control_pk, b.c.name).join(b, b.c.id == m.c.baseline_id)
                                     .where(b.c.framework_id == framework_id).order_by(b.c.id)):
        member.setdefault(pk, []).append(name)
    about = {"framework": framework["name"], "version": framework["version"], "source": framework["source"]}
    records = [row | about | {"baselines": ";".join(member.get(row["id"], [])),
                              "withdrawn": "yes" if row["withdrawn"] else ""}
               for row in rows(ctx.conn, select(c).where(c.c.framework_id == framework_id).order_by(c.c.sort))]
    ctx.audit("framework.export", "framework", framework_id, after={"controls": len(records)})
    filename = re.sub(r"[^A-Za-z0-9.-]+", "-", f"{framework['name']}-{framework['version']}").strip("-")
    return Response(to_csv(CSV_FIELDS, records), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'})


@router.post("/frameworks/import", status_code=201)
def import_framework(key: str = Form(), name: str = Form(), version: str = Form(), source: str = Form(),
                     source_url: str = Form(""), target_maturity: int = Form(3, ge=0, le=5),
                     file: UploadFile = File(), ctx: Ctx = require("frameworks", "create")):
    """Columns: control_id, title, statement, family, guidance, parent_control_id, baselines (a;b)."""
    records = read_records(file)
    if not records or any(not r.get("control_id") or not r.get("title") for r in records):
        raise HTTPException(422, "Every row needs a control_id and a title")
    try:
        framework_id = catalog.insert_framework(ctx.conn, dict(
            key=key, name=name, version=version, source=source, source_url=source_url,
            retrieved_on=func.current_date(), target_maturity=target_maturity), records, ctx.org_id)
    except IntegrityError:
        raise HTTPException(409, "That framework version exists, or the file repeats a control_id")
    pks = dict(ctx.conn.execute(select(T.controls.c.control_id, T.controls.c.id)
                                .where(T.controls.c.framework_id == framework_id)).all())
    levels: dict[str, list[int]] = {}
    for r in records:
        for level in filter(None, (x.strip() for x in r.get("baselines", "").split(";"))):
            levels.setdefault(level, []).append(pks[r["control_id"]])
    for level, members in levels.items() or []:
        catalog.add_baseline(ctx.conn, framework_id, level, members, ctx.org_id)
    ctx.audit("framework.import", "framework", framework_id, after={"name": name, "controls": len(records)})
    return {"id": framework_id, "controls": len(records), "baselines": list(levels)}


class FrameworkIn(BaseModel):
    key: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=150)
    version: str = Field(min_length=1, max_length=40)
    source: str = ""
    target_maturity: int = Field(default=3, ge=0, le=5)


class ControlIn(BaseModel):
    control_id: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=300)
    family: str = ""
    statement: str = ""


@router.post("/frameworks", status_code=201)
def create_framework(body: FrameworkIn, ctx: Ctx = require("frameworks", "create")):
    try:
        framework = add(ctx.conn, T.frameworks, org_id=ctx.org_id, **body.model_dump())
    except IntegrityError:
        raise HTTPException(409, "That framework version exists")
    ctx.audit("framework.create", "framework", framework["id"], after=framework)
    return framework


@router.post("/frameworks/{framework_id}/controls", status_code=201)
def add_control(framework_id: int, body: ControlIn, ctx: Ctx = require("frameworks", "create")):
    if ctx.row(T.frameworks, framework_id, "Framework")["org_id"] is None:
        raise HTTPException(403, "Shared frameworks cannot be changed")
    last = ctx.conn.execute(select(func.coalesce(func.max(T.controls.c.sort), -1))
                            .where(T.controls.c.framework_id == framework_id)).scalar()
    try:
        control = add(ctx.conn, T.controls, org_id=ctx.org_id, framework_id=framework_id, sort=last + 1,
                      **body.model_dump())
    except IntegrityError:
        raise HTTPException(409, "That control ID exists in this framework")
    ctx.audit("control.create", "control", control["id"], after=control)
    return control


@router.delete("/frameworks/{framework_id}", status_code=204)
def delete_framework(framework_id: int, ctx: Ctx = require("frameworks", "delete")):
    before = ctx.row(T.frameworks, framework_id, "Framework")
    if before["org_id"] is None:
        raise HTTPException(403, "Shared frameworks cannot be deleted")
    try:
        with ctx.conn.begin_nested():
            remove(ctx.conn, T.frameworks, framework_id)
    except IntegrityError:
        raise HTTPException(409, "A system or policy still uses this framework")
    ctx.audit("framework.delete", "framework", framework_id, before)


# ---------- mappings ----------

class MappingIn(BaseModel):
    source_control: int
    target_control: int
    relation: str = "related"
    source_note: str = ""


@router.get("/mappings")
def list_mappings(control_pk: int | None = None, ctx: Ctx = require("frameworks")):
    m, s, t = T.mappings, T.controls.alias("s"), T.controls.alias("t")
    query = (select(m, s.c.control_id.label("source_id"), t.c.control_id.label("target_id"),
                    s.c.title.label("source_title"), t.c.title.label("target_title"))
             .join(s, s.c.id == m.c.source_control).join(t, t.c.id == m.c.target_control))
    if control_pk:
        query = query.where(or_(m.c.source_control == control_pk, m.c.target_control == control_pk))
    return rows(ctx.conn, query.order_by(m.c.id).limit(2000))


@router.post("/mappings", status_code=201)
def create_mapping(body: MappingIn, ctx: Ctx = require("frameworks", "create")):
    ctx.row(T.controls, body.source_control, "Control")
    ctx.row(T.controls, body.target_control, "Control")
    try:
        mapping = add(ctx.conn, T.mappings, org_id=ctx.org_id, **body.model_dump())
    except IntegrityError:
        raise HTTPException(409, "That mapping exists")
    ctx.audit("mapping.create", "mapping", mapping["id"], after=mapping)
    return mapping


@router.post("/mappings/import", status_code=201)
def import_mappings(source_framework: int = Form(), target_framework: int = Form(), file: UploadFile = File(),
                    ctx: Ctx = require("frameworks", "create")):
    """Columns: source_id, target_id, relation (equivalent/related), source_note."""
    def ids(framework_id):
        return dict(ctx.conn.execute(select(T.controls.c.control_id, T.controls.c.id)
                                     .where(T.controls.c.framework_id == framework_id)).all())

    source, target = ids(source_framework), ids(target_framework)
    have = {(r["source_control"], r["target_control"]) for r in rows(ctx.conn, select(T.mappings))}
    added, unknown = 0, []
    for r in read_records(file):
        pair = source.get(r.get("source_id", "")), target.get(r.get("target_id", ""))
        if None in pair:
            unknown.append(f"{r.get('source_id')} -> {r.get('target_id')}")
        elif pair not in have:
            add(ctx.conn, T.mappings, org_id=ctx.org_id, source_control=pair[0], target_control=pair[1],
                relation=r.get("relation") or "related", source_note=r.get("source_note", ""))
            have.add(pair)
            added += 1
    ctx.audit("mapping.import", "mapping", None, after={"added": added, "unknown": len(unknown)})
    return {"added": added, "unknown": unknown[:100]}
