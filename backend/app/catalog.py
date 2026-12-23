"""Framework import.

NIST SP 800-53 Rev. 5 comes from the official OSCAL files in usnistgov/oscal-content.
Other frameworks come from a CSV or JSON file supplied by the user. No control text,
ID or mapping is ever written by hand or generated.

    python -m app.catalog          download (once) and import NIST 800-53, 800-171 and CSF 2.0
    python -m app.canada           ITSG-33, ITSP.10.033, ITSP.10.171 (read its note on reuse first)
"""
import json
import re
import urllib.request
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, select

from .config import ROOT, settings
from .db import T, add, one

BASE = "https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov/SP800-53/rev5/json/"
CATALOG = "NIST_SP-800-53_rev5_catalog.json"
BASELINES = {name.title(): f"NIST_SP-800-53_rev5_{name}-baseline_profile.json"
             for name in ("LOW", "MODERATE", "HIGH", "PRIVACY")}
CACHE = ROOT / ".devdata" / "oscal"
CPCSC = json.loads((Path(__file__).parent / "data" / "cpcsc.json").read_text("utf-8"))
CPCSC_KEY = "cpcsc-level-1"


def fetch(filename: str, base: str = BASE) -> dict:
    path = CACHE / filename
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(base + filename, timeout=60) as response:
            path.write_bytes(response.read())
    return json.loads(path.read_text("utf-8"))


def _label(control: dict) -> str:
    """The printed ID such as AC-2(1); falls back to the OSCAL id."""
    for prop in control.get("props", []):
        if prop["name"] == "label" and prop.get("class") != "zero-padded":
            return prop["value"]
    return control["id"].upper()


def _prose(part: dict, params: dict, depth: int = 0) -> list[str]:
    lines = []
    label = next((p["value"] for p in part.get("props", []) if p["name"] == "label"), "")
    if part.get("prose"):
        lines.append("  " * max(depth - 1, 0) + f"{label} {_fill(part['prose'], params)}".strip())
    for child in part.get("parts", []):
        lines += _prose(child, params, depth + 1)
    return lines


def _fill(text: str, params: dict) -> str:
    """Replace OSCAL parameter placeholders with their NIST labels or choices."""
    def replace(match):
        param = params.get(match.group(1), {})
        if "select" in param:
            choices = "; ".join(_fill(c, params) for c in param["select"].get("choice", []))
            return f"[Selection: {choices}]"
        return f"[Assignment: {param.get('label', match.group(1))}]"
    return re.sub(r"\{\{\s*insert:\s*param,\s*([\w.\-]+)\s*\}\}", replace, text)


def parse_oscal(catalog: dict) -> list[dict]:
    found: list[dict] = []

    def walk(control: dict, family: str, parent: str | None, params: dict):
        params = params | {p["id"]: p for p in control.get("params", [])}
        parts = {p["name"]: p for p in control.get("parts", [])}
        status = next((p["value"] for p in control.get("props", []) if p["name"] == "status"), "")
        label = _label(control)
        found.append(dict(
            oscal_id=control["id"], control_id=label, family=family, title=control["title"],
            statement="\n".join(_prose(parts.get("statement", {}), params)),
            guidance="\n".join(_prose(parts.get("guidance", {}), params)),
            parent_control_id=parent, sort=len(found), withdrawn=status == "withdrawn"))
        for child in control.get("controls", []):
            walk(child, family, label, params)

    for group in catalog["catalog"]["groups"]:
        for control in group.get("controls", []):
            walk(control, f"{group['id'].upper()} - {group['title']}", None, {})
    return found


def insert_framework(conn, meta: dict, controls: list[dict], org_id: int | None = None) -> int:
    framework = add(conn, T.frameworks, org_id=org_id, **meta)
    conn.execute(T.controls.insert(), [
        {**{k: c.get(k, "") for k in ("control_id", "family", "title", "statement", "guidance")},
         "parent_control_id": c.get("parent_control_id") or None, "sort": i,
         "withdrawn": bool(c.get("withdrawn")), "framework_id": framework["id"], "org_id": org_id}
        for i, c in enumerate(controls)])
    return framework["id"]


def add_baseline(conn, framework_id: int, name: str, control_pks: list[int], org_id: int | None = None):
    baseline = add(conn, T.baselines, framework_id=framework_id, name=name, org_id=org_id)
    if control_pks:
        conn.execute(T.baseline_controls.insert(), [
            {"baseline_id": baseline["id"], "control_pk": pk, "org_id": org_id} for pk in control_pks])


def import_nist(conn) -> int:
    existing = one(conn, select(T.frameworks).where(T.frameworks.c.key == "nist-800-53",
                                                    T.frameworks.c.org_id.is_(None)))
    if existing:
        return existing["id"]
    catalog = fetch(CATALOG)
    controls = parse_oscal(catalog)
    framework_id = insert_framework(conn, dict(
        key="nist-800-53", name="NIST SP 800-53",
        version=f"Rev. {catalog['catalog']['metadata']['version']}",
        source="NIST usnistgov/oscal-content", source_url=BASE + CATALOG,
        retrieved_on=date.today(), target_maturity=3), controls)
    pks = dict(conn.execute(select(T.controls.c.control_id, T.controls.c.id)
                            .where(T.controls.c.framework_id == framework_id)).all())
    by_oscal = {c["oscal_id"]: pks[c["control_id"]] for c in controls}
    for name, filename in BASELINES.items():
        profile = fetch(filename)["profile"]
        ids = [i for imp in profile["imports"] for inc in imp.get("include-controls", [])
               for i in inc.get("with-ids", [])]
        add_baseline(conn, framework_id, name, [by_oscal[i] for i in ids if i in by_oscal])
    return framework_id


MORE_NIST = {
    "nist-800-171": ("NIST SP 800-171", "Rev. 3", "SP800-171/rev3/json/", "NIST_SP800-171_rev3_catalog.json"),
    "nist-csf": ("NIST Cybersecurity Framework", "2.0", "CSF/v2.0/json/", "NIST_CSF_v2.0_catalog.json"),
}
OSCAL_ROOT = "https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov/"


def parse_requirements(catalog: dict) -> list[dict]:
    """OSCAL catalogs whose IDs are the printed IDs (SP 800-171, CSF)."""
    found: list[dict] = []

    def all_prose(part: dict) -> list[str]:
        return ([part["prose"]] if part.get("prose") else []) + [x for p in part.get("parts", []) for x in all_prose(p)]

    def walk(control: dict, family: str, parent: str | None, params: dict):
        params = params | {p["id"]: p for p in control.get("params", [])}
        parts = control.get("parts", [])
        control_id = control["id"].removeprefix("SP_800_171_")
        statement = "\n".join(line for p in parts if p["name"] == "statement" for line in _prose(p, params))
        statement = re.sub(r"SR-\d\d\.\d\d\.\d\d\.", "", statement)
        guidance = "\n".join(_fill(x, params) for p in parts if p["name"] == "guidance" for x in all_prose(p))
        title = control["title"]
        if title == control_id and parent:  # CSF subcategories are untitled: use the category's title
            title = next(c["title"] for c in found if c["control_id"] == parent)
        withdrawn = any(p["name"] == "status" and p["value"] == "withdrawn" for p in control.get("props", []))
        found.append(dict(control_id=control_id, family=family, title=title, statement=statement,
                          guidance=guidance, parent_control_id=parent, withdrawn=withdrawn))
        for child in control.get("controls", []):
            walk(child, family, control_id, params)

    for group in catalog["catalog"]["groups"]:
        for control in group.get("controls", []):
            walk(control, f"{group['id'].removeprefix('SP_800_171_')} - {group['title']}", None, {})
    return found


def import_more_nist(conn) -> dict[str, int]:
    done = {}
    for key, (name, version, folder, filename) in MORE_NIST.items():
        if one(conn, select(T.frameworks).where(T.frameworks.c.key == key, T.frameworks.c.org_id.is_(None))):
            continue
        controls = parse_requirements(fetch(filename, OSCAL_ROOT + folder))
        insert_framework(conn, dict(key=key, name=name, version=version, source="NIST usnistgov/oscal-content",
                                    source_url=OSCAL_ROOT + folder + filename, retrieved_on=date.today(),
                                    target_maturity=3), controls)
        done[name] = len(controls)
    return done


def import_cpcsc(conn) -> int:
    """CPCSC Level 1: control IDs and titles only.

    Canada.ca does not allow commercial redistribution without written permission, so the
    official criteria are linked, not copied.
    """
    existing = one(conn, select(T.frameworks).where(T.frameworks.c.key == CPCSC_KEY,
                                                    T.frameworks.c.org_id.is_(None)))
    if existing:
        return existing["id"]
    note = f"Read the official assessment criteria for this control at {CPCSC['level1_url']}"
    framework_id = insert_framework(conn, dict(
        key=CPCSC_KEY, name="CPCSC Level 1", version="ITSP.10.171",
        source="Government of Canada, CPCSC Level 1 criteria (IDs and titles)", source_url=CPCSC["level1_url"],
        retrieved_on=date.fromisoformat(CPCSC["retrieved_on"]), target_maturity=3),
        [{"control_id": i, "title": title, "statement": note} for i, title in CPCSC["level1_controls"]])
    pks = [r[0] for r in conn.execute(select(T.controls.c.id).where(T.controls.c.framework_id == framework_id)
                                      .order_by(T.controls.c.sort))]
    add_baseline(conn, framework_id, "Level 1", pks)
    return framework_id


if __name__ == "__main__":
    owner = create_engine(settings.owner_database_url)
    T.frameworks  # load table definitions
    with owner.begin() as connection:
        import_cpcsc(connection)
        fid = import_nist(connection)
        total = connection.execute(select(T.controls.c.id).where(T.controls.c.framework_id == fid)).all()
        print(f"NIST SP 800-53 imported: {len(total)} controls and enhancements")
        for name, count in import_more_nist(connection).items():
            print(f"{name} imported: {count} entries")
