"""Refresh the generated files in contracts/ from this backend."""
import json
import shutil
import sys
from pathlib import Path

import yaml

BACKEND = Path(__file__).resolve().parents[1]
CONTRACTS = BACKEND.parent / "contracts"
sys.path.insert(0, str(BACKEND))
from app.main import app  # noqa: E402

CONTRACTS.mkdir(exist_ok=True)
spec = json.loads(json.dumps(app.openapi()))
(CONTRACTS / "openapi.yaml").write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), "utf-8")
shutil.copy(BACKEND / "alembic" / "sql" / "0001_initial.sql", CONTRACTS / "schema.sql")


def demo_data() -> dict:
    """The demo organizations as portable JSON (no ids, no password hashes)."""
    from sqlalchemy import create_engine, text
    from app.config import settings
    queries = {
        "users": "SELECT u.email, u.name, r.name AS role FROM users u JOIN roles r ON r.id = u.role_id WHERE u.org_id = :o ORDER BY u.id",
        "systems": "SELECT name, description, scope, stage, is_common_service FROM systems WHERE org_id = :o ORDER BY id",
        "assessments": "SELECT s.name AS system, c.control_id, a.status, a.maturity, a.priority, a.statement, a.review_state FROM assessments a JOIN systems s ON s.id = a.system_id JOIN controls c ON c.id = a.control_pk WHERE a.org_id = :o ORDER BY s.id, c.sort",
        "policies": "SELECT name, status, assessment_status, maturity FROM policies WHERE org_id = :o ORDER BY id",
        "risks": "SELECT title, likelihood, impact, residual_likelihood, residual_impact, status FROM risks WHERE org_id = :o ORDER BY id",
        "tasks": "SELECT p.name AS plan, t.title, t.status, t.is_milestone, t.due_date - t.start_date AS days FROM tasks t JOIN plans p ON p.id = t.plan_id WHERE t.org_id = :o ORDER BY t.id",
    }
    with create_engine(settings.owner_database_url).connect() as conn:
        orgs = conn.execute(text("SELECT id, name, slug FROM organizations WHERE is_demo ORDER BY id")).all()
        return {"note": "Fictional demo data", "organizations": [
            {"name": o.name, "slug": o.slug} | {k: [dict(r) for r in conn.execute(text(q), {"o": o.id}).mappings()]
                                                 for k, q in queries.items()} for o in orgs]}


data = demo_data()
if data["organizations"]:
    (CONTRACTS / "demo-data.json").write_text(json.dumps(data, indent=1) + "\n", "utf-8")
print(f"contracts/openapi.yaml: {len(spec['paths'])} paths")
