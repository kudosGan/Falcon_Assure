"""CSV and PDF output."""
import csv
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

styles = getSampleStyleSheet()


def safe_cell(value) -> str:
    """Stop spreadsheet programs from running a cell as a formula."""
    text = "" if value is None else ", ".join(map(str, value)) if isinstance(value, list) else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def to_csv(fields: list[str], records: list[dict]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(fields)
    writer.writerows([safe_cell(r.get(f)) for f in fields] for r in records)
    return out.getvalue().encode("utf-8-sig")


def p(text, style="BodyText") -> Paragraph:
    return Paragraph(escape(str(text if text is not None else "")).replace("\n", "<br/>"), styles[style])


def table(header: list[str], body: list[list], widths=None) -> Table:
    cells = [[p(c) for c in row] for row in [header, *body]]
    t = Table(cells, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#d7eeea")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9bb8b3")),
        ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return t


def pdf(title: str, blocks: list, wide: bool = False) -> bytes:
    """blocks: strings are headings or paragraphs; tables are passed through."""
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(letter) if wide else letter, title=title)
    story = [p(title, "Title"), Spacer(1, 12)]
    for block in blocks:
        if isinstance(block, str):
            story.append(p(block[2:], "Heading2") if block.startswith("# ") else p(block))
        else:
            story += [block, Spacer(1, 10)]
    doc.build(story)
    return out.getvalue()
