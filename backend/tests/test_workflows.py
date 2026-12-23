"""The five main use cases, end to end through the API."""


def evidence(org, assessment_id, text=b"record"):
    return org.admin.ok("POST", f"/api/assessments/{assessment_id}/evidence", files={"file": ("e.txt", text)})


def assess(org, assessment_id, status="compliant", maturity=3):
    return org.admin.ok("PATCH", f"/api/assessments/{assessment_id}",
                        json={"status": status, "maturity": maturity, "statement": "We do this."})


def test_authorize_a_new_system(org):
    system = org.system("New app")
    base = f"/api/systems/{system['id']}"
    approver = org.user("Compliance Manager")
    org.admin.ok("POST", f"{base}/advance")  # scope -> assess
    assert org.admin.post(f"{base}/advance").status_code == 422  # nothing assessed yet
    records = org.assessments(system["id"])
    for r in records:
        assess(org, r["id"])
        evidence(org, r["id"])
        org.admin.ok("POST", f"/api/assessments/{r['id']}/submit")
    org.admin.ok("POST", f"{base}/advance")  # assess -> review
    # Separation of duties: the owner cannot approve their own control.
    assert org.admin.post(f"/api/assessments/{records[0]['id']}/approve").status_code == 403
    for r in records:
        approver.ok("POST", f"/api/assessments/{r['id']}/approve")
    org.admin.ok("POST", f"{base}/advance")
    done = org.admin.ok("POST", f"{base}/advance")
    assert done["stage"] == "authorized" and done["authorized_at"]
    report = org.admin.get(f"{base}/report.pdf")
    assert report.content.startswith(b"%PDF")


def test_supplier_gap_analysis_plan_and_ssp(org):
    system = org.system("Supplier")
    records = org.assessments(system["id"])
    assess(org, records[0]["id"], "deficient", 1)
    draft = org.admin.ok("POST", "/api/ai/gap-analysis", json={"system_id": system["id"]})
    assert draft["provider"] == "mock" and draft["outcome"] == "draft"
    assert org.admin.ok("GET", "/api/plans") == []  # a draft changes nothing
    applied = org.admin.ok("POST", f"/api/ai/drafts/{draft['id']}/accept", json={})
    plan = org.admin.ok("GET", f"/api/plans/{applied['plan_id']}")
    assert plan["tasks"] and plan["tasks"][0]["assessment_id"]
    assert b"TC-1" in org.admin.get(f"/api/systems/{system['id']}/poam.csv").content
    assert org.admin.get(f"/api/systems/{system['id']}/ssp.pdf").content.startswith(b"%PDF")


def test_move_to_another_framework(org):
    system = org.system("Old")
    records = org.assessments(system["id"])
    assess(org, records[0]["id"])
    evidence(org, records[0]["id"])
    assess(org, records[1]["id"])
    csv = "control_id,title,statement\nNEW-1,One,First\nNEW-2,Two,Second\nNEW-3,Three,Third\n"
    new = org.admin.ok("POST", "/api/frameworks/import", files={"file": ("f.csv", csv)},
                       data={"key": "new", "name": "New", "version": "1", "source": "test"})
    mapping = "source_id,target_id,relation\nTC-1,NEW-1,equivalent\nTC-2,NEW-2,related\n"
    result = org.admin.ok("POST", "/api/mappings/import", files={"file": ("m.csv", mapping)},
                          data={"source_framework": org.framework_id, "target_framework": new["id"]})
    assert result["added"] == 2
    moved = org.admin.ok("POST", f"/api/systems/{system['id']}/migrate",
                         json={"framework_id": new["id"], "name": "Moved"})
    assert moved["mapped"] == 2 and moved["evidence_carried"] == 1
    assert [g["control_id"] for g in moved["gaps"]] == ["NEW-3"]
    status = {r["control_id"]: r["status"] for r in org.assessments(moved["system_id"])}
    assert status == {"NEW-1": "compliant", "NEW-2": "incomplete", "NEW-3": "incomplete"}


def test_risk_is_flagged_treated_and_trended(org):
    system = org.system()
    a = org.assessments(system["id"])[0]
    assess(org, a["id"], "deficient", 1)
    risk = org.admin.ok("GET", "/api/risks")[0]
    assert risk["assessment_id"] == a["id"] and risk["residual_score"] == 9 and risk["level"] == "Medium"
    plan = org.admin.ok("POST", "/api/plans", json={"name": "Treat", "system_id": system["id"]})
    first = org.admin.ok("POST", f"/api/plans/{plan['id']}/tasks", json={
        "title": "Fix", "risk_id": risk["id"], "start_date": "2026-01-01", "due_date": "2026-01-05"})
    second = org.admin.ok("POST", f"/api/plans/{plan['id']}/tasks", json={
        "title": "Verify", "depends_on": first["id"], "start_date": "2026-01-06", "due_date": "2026-01-07"})
    loop = org.admin.put(f"/api/tasks/{first['id']}", json={
        "title": "Fix", "depends_on": second["id"], "start_date": "2026-01-01", "due_date": "2026-01-05"})
    assert loop.status_code == 422
    fields = {k: risk[k] for k in ("title", "system_id", "likelihood", "impact", "assessment_id")}
    org.admin.ok("PUT", f"/api/risks/{risk['id']}", json=fields | {
        "residual_likelihood": 1, "residual_impact": 2, "status": "mitigated"})
    board = org.admin.ok("GET", "/api/risk-dashboard")
    assert board["score"] == 2 and board["max_score"] == 25 and board["matrix"][0][1] == 1
    assert board["trend"][-1]["score"] == 2


def test_shared_services_and_policies_reach_every_system(org):
    service = org.system("Identity", is_common_service=True)
    children = [org.system("One"), org.system("Two")]
    source = org.assessments(service["id"])[0]
    assess(org, source["id"])
    for child in children:
        assert org.admin.ok("POST", f"/api/systems/{child['id']}/inherit",
                            json={"service_id": service["id"]})["inherited"] == 4
    assess(org, source["id"], "deficient", 1)  # a change on the service reaches the children
    for child in children:
        row = org.assessments(child["id"])[0]
        assert row["status"] == "deficient" and row["inherited_from_name"] == "Identity"
        assert org.admin.patch(f"/api/assessments/{row['id']}", json={"priority": True}).status_code == 409

    control = org.assessments(service["id"])[1]["control_pk"]
    policy = org.admin.ok("POST", "/api/policies", json={"name": "P", "body": "Rules", "control_pks": [control]})
    assert org.admin.post(f"/api/policies/{policy['id']}/apply").status_code == 409  # still a draft
    org.admin.ok("PATCH", f"/api/policies/{policy['id']}",
                 json={"status": "published", "assessment_status": "compliant", "maturity": 3})
    applied = org.admin.ok("POST", f"/api/policies/{policy['id']}/apply")
    assert applied["systems"] == 1  # only the service is changed directly...
    assert org.assessments(children[0]["id"])[1]["status"] == "compliant"  # ...children follow it


def test_ai_never_sets_compliance_and_can_be_turned_off(org):
    a = org.assessments(org.system()["id"])[0]
    draft = org.admin.ok("POST", "/api/ai/draft-statement", json={"assessment_id": a["id"]})
    org.admin.ok("POST", f"/api/ai/drafts/{draft['id']}/accept",
                 json={"output": {"statement": "Edited by a person", "status": "compliant"}})
    after = org.admin.ok("GET", f"/api/assessments/{a['id']}")
    assert after["status"] == "incomplete" and after["ai_generated"] and after["statement"] == "Edited by a person"
    assert org.admin.ok("GET", "/api/ai/drafts")[0]["outcome"] == "edited"
    org.admin.ok("PATCH", "/api/organization", json={"ai_enabled": False})
    assert org.admin.post("/api/ai/draft-statement", json={"assessment_id": a["id"]}).status_code == 403


def test_removing_the_last_evidence_reopens_the_control(org):
    a = org.assessments(org.system()["id"])[0]
    assess(org, a["id"])
    saved = evidence(org, a["id"])
    org.admin.ok("DELETE", f"/api/evidence/{saved['id']}")
    assert org.admin.ok("GET", f"/api/assessments/{a['id']}")["status"] == "incomplete"


def test_workflow_endpoint_lists_stages_and_blockers(org):
    system = org.system("Flow", scope="")
    flow = org.admin.ok("GET", f"/api/systems/{system['id']}/workflow")
    assert flow["stage"] == "scope" and flow["stages"][-1] == "authorized"
    assert "Describe the scope" in flow["blockers"]


def test_worker_sends_review_reminders_once_due(org):
    from datetime import date, timedelta
    from app.worker import run_daily
    org.admin.ok("POST", "/api/policies", json={"name": "Backup", "owner_id": org.me["id"],
                                                "review_due": str(date.today() + timedelta(days=14))})
    assert run_daily() >= 1
    assert any("Backup" in n["message"] for n in org.admin.ok("GET", "/api/notifications"))
