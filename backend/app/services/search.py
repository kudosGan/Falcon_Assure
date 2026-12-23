"""Retrieval over an organization's own text, stored in pgvector.

Embeddings are a local word-hashing vector: no text leaves the machine and no model is
needed, but it matches shared words rather than meaning. Replace embed() to upgrade.
Row-level security and the explicit org filter both apply before anything reaches a model.
"""
import hashlib
import math
import re

from sqlalchemy import select, text

from ..db import T, get

DIMENSIONS = 256
STOPWORDS = set("the a an and or of to in is are was were be for on with that this it as by at from our we "
                "what which how do does".split())


def embed(content: str) -> str:
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"[a-zA-Z0-9\-()]{2,}", content.lower()):
        word = word.strip("-()")
        if word in STOPWORDS or not word:
            continue
        if len(word) > 4 and word.endswith("s"):
            word = word[:-1]
        slot = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest(), "big")
        vector[slot % DIMENSIONS] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return "[" + ",".join(f"{v / norm:.5f}" for v in vector) + "]"


def drop(conn, source_type: str, source_id: int):
    conn.execute(text("DELETE FROM chunks WHERE source_type = :t AND source_id = :i"),
                 {"t": source_type, "i": source_id})


def index(conn, org_id: int, source_type: str, source_id: int, label: str, content: str,
          system_id: int | None = None):
    drop(conn, source_type, source_id)
    for start in range(0, min(len(content), 40_000), 900):
        piece = content[start:start + 1000]
        conn.execute(text(
            "INSERT INTO chunks (org_id, system_id, source_type, source_id, label, content, embedding) "
            "VALUES (:o, :s, :t, :i, :l, :c, cast(:e AS vector))"),
            {"o": org_id, "s": system_id, "t": source_type, "i": source_id, "l": label, "c": piece,
             "e": embed(f"{label} {piece}")})


def index_assessment(conn, a: dict):
    control = get(conn, T.controls, a["control_pk"])
    system = get(conn, T.systems, a["system_id"])
    label = f"{control['control_id']} on {system['name']}"
    index(conn, a["org_id"], "assessment", a["id"], label,
          f"{label}: {control['title']}. Status {a['status']}. {a['statement']}", a["system_id"])


def find(ctx, query: str, limit: int = 8) -> list[dict]:
    """ctx carries the tenant; system-linked chunks also respect the user's attributes."""
    visible = [r[0] for r in ctx.conn.execute(select(T.systems.c.id).where(
        T.systems.c.id.in_(ctx.visible_systems())))]
    allowed = [t for t, feature in (("system", "systems"), ("assessment", "assessments"),
                                    ("evidence", "evidence"), ("policy", "policies"), ("risk", "risks"))
               if ctx.can(feature, "read")]
    result = ctx.conn.execute(text(
        "SELECT source_type, source_id, label, content, embedding <=> cast(:q AS vector) AS distance "
        "FROM chunks WHERE org_id = :o AND source_type = ANY(:types) "
        "AND (system_id IS NULL OR system_id = ANY(:systems)) "
        "ORDER BY distance LIMIT :n"),
        {"q": embed(query), "o": ctx.org_id, "types": allowed, "systems": visible, "n": limit})
    return [dict(r) for r in result.mappings() if r["distance"] < 0.97]
