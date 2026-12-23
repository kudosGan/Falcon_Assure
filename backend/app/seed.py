"""Demo data: two fictional organizations, clearly marked. Safe to re-run; --reset rebuilds them.

    python -m app.seed [--reset]

The password for every demo account is DEMO_PASSWORD below. Demo mode only.
"""
import sys
from datetime import date, timedelta

from sqlalchemy import create_engine, delete, func, select, update

from . import security
from .catalog import import_nist
from .config import settings
from .db import T, add, change, one, rows, set_tenant
from .routers.systems import store_evidence
from .services import compliance, risk as scoring, search

DEMO_PASSWORD = "Demo-Falcon-2026!"
ORGS = [("Northwind Aerospace (Demo)", "demo-northwind", "northwind.example"),
        ("Maple Health Services (Demo)", "demo-maple", "maple.example")]
PEOPLE = [("admin", "Alex Admin", "Org Admin"), ("manager", "Morgan Manager", "Compliance Manager"),
          ("owner", "Casey Owner", "Control Owner"), ("auditor", "Jordan Auditor", "Auditor")]
STATEMENTS = {
    "compliant": "DEMO: The IT operations team performs this monthly and keeps the ticket as a record.",
    "deficient": "DEMO: A procedure exists but has not been followed since the last reorganization.",
}


def pdf_note(text: str) -> bytes:
    return f"DEMO EVIDENCE - fictional\n\n{text}\n".encode()


def seed_org(conn, name: str, slug: str, domain: str):
    from .routers.accounts import create_organization
    org_id, roles = create_organization(conn, name, slug)
    change(conn, T.organizations, org_id, is_demo=True, ai_provider="claude")
    password = security.hash_password(DEMO_PASSWORD)
    users = {key: add(conn, T.users, org_id=org_id, email=f"{key}@{domain}", name=f"{full} (demo)",
                      password_hash=password, role_id=roles[role])["id"] for key, full, role in PEOPLE}

    nist = import_nist(conn)
    baseline = one(conn, select(T.baselines).where(T.baselines.c.framework_id == nist,
                                                   T.baselines.c.name == "Low"))
    pks = [r[0] for r in conn.execute(
        select(T.controls.c.id).join(T.baseline_controls, T.baseline_controls.c.control_pk == T.controls.c.id)
        .where(T.baseline_controls.c.baseline_id == baseline["id"]).order_by(T.controls.c.sort))]

    def system(title, description, common=False, sample=None):
        record = add(conn, T.systems, org_id=org_id, name=title, description=description,
                     scope="DEMO: all components, users and data of the service.", owner_id=users["owner"],
                     framework_id=nist, baseline_id=baseline["id"], is_common_service=common)
        compliance.create_assessments(conn, org_id, record, sample or pks)
        search.index(conn, org_id, "system", record["id"], title, f"{title}. {description}", record["id"])
        return record

    service = system("Corporate Identity Service", "DEMO shared sign-in and account management.", True, pks[:25])
    portal = system("Supplier Portal", "DEMO web portal where suppliers exchange purchase orders.")
    payroll = system("Payroll System", "DEMO payroll processing for employees.", sample=pks[:40])

    for record in (service, portal, payroll):
        change(conn, T.systems, record["id"], stage="assess")

    a = T.assessments
    for record, pattern in ((service, ["compliant"] * 8 + ["deficient"] + ["compliant"] * 3),
                            (portal, ["compliant"] * 6 + ["deficient", "compliant", "deficient", "compliant"] * 4),
                            (payroll, ["compliant", "deficient", "compliant"] * 3)):
        items = rows(conn, select(a).where(a.c.system_id == record["id"]).order_by(a.c.id))
        for i, (item, status) in enumerate(zip(items, pattern)):
            after = change(conn, a, item["id"], status=status, maturity=3 if status == "compliant" else 1,
                           statement=STATEMENTS[status], priority=status == "deficient" and i % 2 == 0,
                           review_state="approved" if status == "compliant" else "draft",
                           approved_by=users["manager"] if status == "compliant" else None,
                           approved_at=func.now() if status == "compliant" else None)
            search.index_assessment(conn, after)
            if status == "compliant":
                store_evidence(conn, org_id, after, f"demo-record-{i + 1}.txt",
                               pdf_note("Monthly check completed. Ticket DEMO-100."), users["owner"])
            else:
                compliance.flag_risk(conn, after)
    compliance.inherit(conn, payroll, service, users["manager"])

    policy = add(conn, T.policies, org_id=org_id, name="Access Control Policy (Demo)", status="published",
                 owner_id=users["manager"], review_due=date.today() + timedelta(days=200),
                 assessment_status="compliant", maturity=3)
    body = "DEMO POLICY\n\nAccess is granted by role, approved by the data owner and reviewed quarterly."
    add(conn, T.policy_versions, org_id=org_id, policy_id=policy["id"], version=1, body=body,
        created_by=users["manager"])
    conn.execute(T.policy_controls.insert(), [
        {"org_id": org_id, "policy_id": policy["id"], "control_pk": pk} for pk in pks[:3]])
    search.index(conn, org_id, "policy", policy["id"], policy["name"], body)

    for title, system_record, l, i, rl, ri, status in [
        ("Supplier phishing leads to stolen credentials", portal, 4, 4, 3, 3, "mitigated"),
        ("Unpatched web server is exploited", portal, 3, 5, 3, 5, "unaddressed"),
        ("Payroll data sent to the wrong recipient", payroll, 2, 4, 2, 4, "accepted"),
        ("Legacy file transfer exposes records", payroll, 3, 4, 1, 2, "avoided")]:
        record = add(conn, T.risks, org_id=org_id, title=f"DEMO: {title}", system_id=system_record["id"],
                     likelihood=l, impact=i, residual_likelihood=rl, residual_impact=ri, status=status,
                     owner_id=users["manager"], treatment="DEMO: tracked in the remediation plan.")
        search.index(conn, org_id, "risk", record["id"], record["title"], record["title"], system_record["id"])

    plan = add(conn, T.plans, org_id=org_id, system_id=portal["id"], owner_id=users["manager"],
               name="Portal remediation (Demo)", description="DEMO plan to close portal gaps.")
    today, previous = date.today(), None
    for title, start, length, status, milestone in [
        ("Confirm scope of deficient controls", -20, 7, "done", False),
        ("Update account procedures", -12, 20, "doing", False),
        ("Patch web servers", 3, 14, "todo", False),
        ("Evidence collection", 18, 10, "todo", False),
        ("Ready for review", 30, 0, "todo", True)]:
        task = add(conn, T.tasks, org_id=org_id, plan_id=plan["id"], title=title, status=status,
                   start_date=today + timedelta(days=start), due_date=today + timedelta(days=start + length),
                   assignee_id=users["owner"], is_milestone=milestone, depends_on=previous)
        previous = task["id"]
    add(conn, T.tasks, org_id=org_id, plan_id=plan["id"], parent_id=previous, title="Send evidence index",
        start_date=today + timedelta(days=28), due_date=today + timedelta(days=30), assignee_id=users["manager"])

    # Fictional history so the trend charts have something to show.
    compliance.take_snapshot(conn, org_id)
    current = one(conn, select(T.snapshots).where(T.snapshots.c.org_id == org_id,
                                                  T.snapshots.c.day == today))["data"]
    for back in range(30, 0, -3):
        data = {"compliance": current["compliance"] | {
            "compliant": max(current["compliance"]["compliant"] - back // 2, 0),
            "incomplete": current["compliance"]["incomplete"] + back // 2},
            "risk": current["risk"] | {"score": current["risk"]["score"] + back // 2}}
        conn.execute(T.snapshots.insert().values(org_id=org_id, day=today - timedelta(days=back), data=data))


def seed(reset: bool = False, url: str | None = None):
    if not settings.demo_mode:
        sys.exit("DEMO_MODE is off; demo data was not created.")
    engine = create_engine(url or settings.owner_database_url)
    T.systems  # load table definitions
    with engine.begin() as conn:
        existing = rows(conn, select(T.organizations).where(T.organizations.c.is_demo))
        if existing and not reset:
            print("Demo data already present (use --reset to rebuild).")
            return
        for org in existing:  # the audit log is append-only, so its rows stay
            for table in (T.tasks, T.plans, T.risks, T.assessments, T.policies, T.systems, T.users):
                conn.execute(delete(table).where(table.c.org_id == org["id"]))
            conn.execute(delete(T.organizations).where(T.organizations.c.id == org["id"]))
        for name, slug, domain in ORGS:
            set_tenant(conn, None)
            seed_org(conn, name, slug, domain)
        if not one(conn, select(T.users).where(T.users.c.is_platform_admin)):
            add(conn, T.users, org_id=None, email="platform@falcon.example", name="Platform Admin (demo)",
                password_hash=security.hash_password(DEMO_PASSWORD), is_platform_admin=True)
    print(f"Demo data ready. Sign in as admin@northwind.example / {DEMO_PASSWORD}")


if __name__ == "__main__":
    seed(reset="--reset" in sys.argv)
