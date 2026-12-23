"""Canadian catalogues, downloaded from the Canadian Centre for Cyber Security at install time.

    python -m app.canada

The text is not part of this repository. The terms (https://www.canada.ca/en/transparency/terms.html)
allow non-commercial reproduction with attribution; commercial redistribution needs prior written
permission. That is why importing is a separate command and never runs by itself.

Text is copied from the publications, never written or generated here. Downloads are cached in
.devdata/canada; delete that folder to fetch them again.
"""
import re
import urllib.request
from datetime import date
from html.parser import HTMLParser

import xlrd
from sqlalchemy import create_engine, select, update

from .catalog import CPCSC, CPCSC_KEY, add_baseline, import_cpcsc, insert_framework
from .config import ROOT, settings
from .db import T, one

CACHE = ROOT / ".devdata" / "canada"
SITE = "https://cyber.gc.ca"
GUIDANCE = SITE + "/en/guidance"
ITSG33_URL = SITE + "/sites/default/files/cyber/publications/itsg33-ann4a-eng.xls"
P033_URL = GUIDANCE + "/cyber-security-privacy-risk-management/itsp10033"
P171_URL = GUIDANCE + ("/protecting-specified-information-non-government-canada-systems-and-"
                       "organizations-itsp10171")
MEDIUM_URL = GUIDANCE + ("/cyber-security-privacy-risk-management/suggested-organizational-security-privacy-"
                         "control-activity-profile-medium-impact-itsp10033-01")
MEDIUM = "Medium impact (ITSP.10.033-01)"
P033_FAMILIES = (
    "access-control awareness-training audit-accountability assessment-authorization-monitoring "
    "configuration-management contingency-planning identification-authentication incident-response "
    "maintenance media-protection physical-environmental-protection planning program-management "
    "personnel-security personal-information-handling-transparency risk-assessment "
    "system-services-acquisition system-communications-protection system-information-integrity "
    "supply-chain-risk-management").split()


def download(url: str, name: str) -> bytes:
    path = CACHE / name
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url, headers={"User-Agent": "catalog-importer"})
        with urllib.request.urlopen(request, timeout=120) as response:
            path.write_bytes(response.read())
    return path.read_bytes()


# ---------- a minimal HTML tree, enough for these publications ----------

VOID = {"br", "hr", "img", "input", "meta", "link", "source", "wbr", "area", "col"}


class Node:
    def __init__(self, tag: str, attrs=()):
        self.tag, self.attrs, self.kids = tag, dict(attrs), []

    def all(self, *tags):
        for kid in self.kids:
            if isinstance(kid, Node):
                if kid.tag in tags:
                    yield kid
                yield from kid.all(*tags)

    def children(self, tag: str):
        return [k for k in self.kids if isinstance(k, Node) and k.tag == tag]


class Tree(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].kids.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].kids.append(data)


def parse_html(html: str) -> Node:
    tree = Tree()
    tree.feed(html)
    return tree.root


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _marker(style: str, index: int) -> str:
    if "upr-alph" in style or "upper-alpha" in style:
        return f"{chr(65 + index % 26)}."
    if "lwr-alph" in style or "lower-alpha" in style:
        return f"{chr(97 + index % 26)}."
    return f"{index + 1}."


def lines(node: Node, depth: int = 0) -> list[str]:
    """The text of a fragment, one line per paragraph or list item, list markers kept."""
    out: list[str] = []
    buffer: list[str] = []

    def flush():
        text = clean("".join(buffer))
        buffer.clear()
        if text:
            out.append("  " * depth + text)

    def visit(n):
        if isinstance(n, str):
            buffer.append(n)
        elif n.tag in ("ol", "ul"):
            flush()
            style = f"{n.attrs.get('class', '')} {n.attrs.get('style', '')}"
            start = int(n.attrs.get("start") or 1) - 1
            for i, item in enumerate(n.children("li"), start):
                inner = lines(item, depth + 1)
                if not inner:
                    continue
                marker = _marker(style, i) if n.tag == "ol" else "-"
                if "list-unstyled" in style or "lst-none" in style:
                    marker = ""
                out.append("  " * depth + f"{marker} {inner[0].strip()}".strip())
                out.extend(inner[1:])
        elif n.tag in ("p", "div", "br", "h5", "h6", "tr"):
            flush()
            for kid in n.kids:
                visit(kid)
            flush()
        else:
            for kid in n.kids:
                visit(kid)

    for kid in node.kids:
        visit(kid)
    flush()
    return out


def text(node: Node) -> str:
    return clean("".join(k if isinstance(k, str) else text(k) for k in node.kids))


def segments(html: str, heading: str, stop: str):
    """(heading match, the HTML up to the next heading that ends the section)."""
    for match in re.finditer(heading, html, re.S):
        end = re.compile(stop).search(html, match.end())
        yield match, html[match.end(): end.start() if end else len(html)]


# ---------- ITSG-33 (spreadsheet of Annex 4A profiles, with the Annex 3A definitions) ----------

def parse_itsg33(data: bytes) -> tuple[list[dict], dict[str, list[str]]]:
    sheet = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
    profiles = {"Profile 1 (PBMM)": 16, "Profile 3 (Secret MM)": 19}
    found, chosen = [], {name: [] for name in profiles}
    family_names: dict[str, str] = {}
    for index in range(4, sheet.nrows):
        row = [str(sheet.cell_value(index, c)).strip() for c in range(sheet.ncols)]
        family, number, enhancement, name, definition, guidance = (
            row[0], row[1], row[2].strip("() \t"), row[3], row[5], row[6])
        if not family or not number:
            continue
        base = f"{family}-{int(float(number))}"
        control_id = f"{base}({int(float(enhancement))})" if enhancement else base
        first, _, rest = definition.partition("\n")
        title = name
        if enhancement and "|" in first:  # "PARENT | ENHANCEMENT TITLE" heads the definition
            title, definition = clean(first), rest
        withdrawn = any(v.startswith("Withdrawn") for v in (guidance, row[14], definition))
        found.append(dict(control_id=control_id, family=family_names.setdefault(family, family),
                          title=clean(title), statement=definition.strip(), guidance=guidance,
                          parent_control_id=base if enhancement else None, withdrawn=withdrawn))
        for profile, column in profiles.items():
            if row[column] == "X":
                chosen[profile].append(control_id)
    return found, chosen


# ---------- ITSP.10.033 (one web page per family) ----------

def parse_p033(html: str, family: str) -> list[dict]:
    found = []
    heading = r"<h2[^>]*>\s*([A-Z]{2}-\d{2,3})\s+(.*?)</h2>"
    for match, body in segments(html, heading, r"<h2|</main>"):
        control_id, title = match[1], text(parse_html(match[2]))
        body = body.split('<div class="pull-right')[0]  # the "Top of page" link
        sections: dict[str, Node] = {}
        parts = re.split(r"<h3[^>]*>(.*?)</h3>", body, flags=re.S)
        for name, chunk in zip(parts[1::2], parts[2::2]):
            sections[text(parse_html(name))] = parse_html(chunk)
        get = lambda key: "\n".join(lines(sections[key])) if key in sections else ""
        statement = get("Control") or get("Activity")
        if not statement:  # some controls have "Activity/Control:" in a paragraph, not under a heading
            statement = re.sub(r"^(Activity/Control|Control|Activity):\s*", "", "\n".join(lines(parse_html(parts[0]))))
        related = get("Related controls and activities")
        guidance = "\n".join(x for x in (get("Discussion"), related and f"Related: {related}") if x)
        found.append(dict(control_id=control_id, family=f"{control_id[:2]} - {family}", title=title, statement=statement,
                          guidance=guidance, parent_control_id=None,
                          withdrawn=statement.startswith("Withdrawn")))
        enhancements = sections.get("Enhancements")
        for block in (enhancements.children("ul") if enhancements else []):
            for item in block.children("li"):
                strong = next(item.all("strong"), None)
                number = strong and re.match(r"\((\d+)\)\s*(.*)", text(strong))
                if not number:
                    continue
                statement_lines, notes, discussing = [], [], False
                for inner in item.children("ul"):
                    for entry in inner.children("li"):
                        wrapper = Node("li")
                        wrapper.kids = entry.kids
                        chunk = lines(wrapper)
                        if chunk and chunk[0].startswith(("Discussion:", "Related controls")):
                            discussing = True
                        (notes if discussing else statement_lines).extend(chunk)
                body_text = "\n".join(statement_lines)
                found.append(dict(control_id=f"{control_id}({number[1]})", family=f"{control_id[:2]} - {family}",
                                  title=number[2], statement=body_text, guidance="\n".join(notes),
                                  parent_control_id=control_id,
                                  withdrawn=body_text.startswith("Withdrawn")))
    return found


# ---------- ITSP.10.171 (one web page) ----------

def parse_p171(html: str) -> list[dict]:
    families = {int(m[1]): text(parse_html(m[2]))
                for m in re.finditer(r"<h3[^>]*>\s*3\.(\d+)\s+(.*?)</h3>", html, re.S)}
    found = []
    heading = r"<h4[^>]*>\s*(03\.\d\d\.\d\d)\s+(.*?)</h4>"
    for match, body in segments(html, heading, r"<h[234]|</main>"):
        control_id, title = match[1], text(parse_html(match[2]))
        if title.startswith("Not allocated"):
            continue
        body = re.sub(r"^\s*</summary>", "", body).split("</details>")[0]
        parts = re.split(r"<h5[^>]*>(.*?)</h5>", body, flags=re.S)
        sections = {text(parse_html(n)): "\n".join(lines(parse_html(c))) for n, c in zip(parts[1::2], parts[2::2])}
        number = int(control_id.split(".")[1])
        found.append(dict(control_id=control_id, family=f"3.{number} {families.get(number, '')}".strip(),
                          title=title, statement="\n".join(lines(parse_html(parts[0]))),
                          guidance="\n".join(x for x in (sections.get("Discussion"), sections.get("References")) if x),
                          parent_control_id=None, withdrawn=False))
    return found


def parse_medium_profile(html: str) -> list[str]:
    """IDs marked "Selected" in the profile tables (Table 4.1 to 4.20)."""
    selected = []
    for table in parse_html(html).all("table"):
        if not any(text(c).startswith("Table 4.") for c in table.all("caption")):
            continue
        for row in table.all("tr"):
            cells = [text(c) for c in row.children("td")]
            if len(cells) >= 6 and cells[5].lower() == "selected":
                selected.append(f"{cells[0]}-{cells[1].replace(' ', '')}")
    return selected


def add_medium_profile(conn, selected: list[str]) -> int:
    f, b, c = T.frameworks, T.baselines, T.controls
    framework = one(conn, select(f).where(f.c.key == "itsp-10-033", f.c.org_id.is_(None)))
    if one(conn, select(b).where(b.c.framework_id == framework["id"], b.c.name == MEDIUM)):
        return 0
    pks = dict(conn.execute(select(c.c.control_id, c.c.id).where(c.c.framework_id == framework["id"])).all())
    missing = [i for i in selected if i not in pks]
    if not selected or missing:
        raise ValueError(f"Medium profile: {len(selected)} selected, not in the catalogue: {missing[:10]}")
    add_baseline(conn, framework["id"], MEDIUM, [pks[i] for i in selected])
    return len(selected)


# ---------- import ----------

def _meta(key: str, name: str, version: str, title: str, url: str) -> dict:
    # The attribution the terms ask for: full title, author, and where the original is.
    return dict(key=key, name=name, version=version, source_url=url, retrieved_on=date.today(), target_maturity=3,
                source=f"{title}. Canadian Centre for Cyber Security. Copy of the version available at {url}")


def _import(conn, meta: dict, controls: list[dict], baselines: dict[str, list[str]]) -> int:
    f = T.frameworks
    existing = one(conn, select(f).where(f.c.key == meta["key"], f.c.version == meta["version"], f.c.org_id.is_(None)))
    if existing:
        return 0
    framework_id = insert_framework(conn, meta, controls)
    c = T.controls
    pks = dict(conn.execute(select(c.c.control_id, c.c.id).where(c.c.framework_id == framework_id)).all())
    for name, ids in baselines.items():
        add_baseline(conn, framework_id, name, [pks[i] for i in ids])
    return len(controls)


def _fill_cpcsc_level_1(conn, requirements: list[dict]):
    """The Level 1 checklist ships with titles only; add the ITSP.10.171 text for those IDs."""
    framework_id = import_cpcsc(conn)
    by_id = {r["control_id"]: r for r in requirements}
    c = T.controls
    for control_id, _ in CPCSC["level1_controls"]:
        requirement = by_id[control_id]
        conn.execute(update(c).where(c.c.framework_id == framework_id, c.c.control_id == control_id).values(
            statement=requirement["statement"],
            guidance=f"{requirement['guidance']}\nText from ITSP.10.171. Assessment criteria: {CPCSC['level1_url']}"))


def import_all(conn) -> dict[str, int]:
    """Parse everything first, so a changed page fails before anything is written."""
    itsg33, profiles = parse_itsg33(download(ITSG33_URL, "itsg33-ann4a-eng.xls"))
    p033 = []
    for slug in P033_FAMILIES:
        html = download(f"{P033_URL}/{slug}", f"itsp10033-{slug}.html").decode("utf-8")
        parsed = parse_p033(html, slug.replace("-", " ").capitalize())
        if not parsed:
            raise ValueError(f"No controls found on the ITSP.10.033 page {slug}; its layout may have changed")
        p033 += parsed
    p171 = parse_p171(download(P171_URL, "itsp10171.html").decode("utf-8"))
    if len(p171) != 98 or len(itsg33) < 800:
        raise ValueError(f"Unexpected counts (ITSP.10.171: {len(p171)}, ITSG-33: {len(itsg33)}); check the sources")
    requirement_ids = [r["control_id"] for r in p171]

    done = {
        "ITSG-33": _import(conn, _meta("itsg-33", "ITSG-33", "Annex 3A (2015 profiles)",
                                       "IT security risk management: A lifecycle approach (ITSG-33), Annexes 3A and 4A",
                                       ITSG33_URL), itsg33, profiles),
        "ITSP.10.033": _import(conn, _meta("itsp-10-033", "ITSP.10.033", "March 2026",
                                           "Security and privacy controls and assurance activities catalogue (ITSP.10.033)",
                                           P033_URL), p033, {}),
        "ITSP.10.171": _import(conn, _meta("itsp-10-171", "ITSP.10.171", "October 2025",
                                           "Protecting specified information in non-Government of Canada systems and "
                                           "organizations (ITSP.10.171)", P171_URL), p171,
                               # Level 2 is published as "98 controls"; this standard has exactly 98.
                               {"CPCSC Level 1": [i for i, _ in CPCSC["level1_controls"]],
                                "CPCSC Level 2": requirement_ids}),
    }
    medium = parse_medium_profile(download(MEDIUM_URL, "itsp10033-01.html").decode("utf-8"))
    done[MEDIUM] = add_medium_profile(conn, medium)
    _fill_cpcsc_level_1(conn, p171)
    return done


if __name__ == "__main__":
    owner = create_engine(settings.owner_database_url)
    T.frameworks  # load table definitions
    with owner.begin() as connection:
        for name, count in import_all(connection).items():
            print(f"{name}: {f'{count} controls imported' if count else 'already present'}")
    print("Government of Canada text: non-commercial reproduction only, unless you have written permission.")
