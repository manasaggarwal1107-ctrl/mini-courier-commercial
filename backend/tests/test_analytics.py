"""Phase 10: KPI formulas, empty data, finance aggregation, permissions, exports and tenant isolation."""
import csv
import io
import uuid
from datetime import date, datetime, timedelta, timezone

from api_support import EXPRESS_SUBTOTAL, EXPRESS_TOTAL, setup_billing


def _deliver(owner, sid):
    for status in ("picked_up", "out_for_delivery", "delivered"):
        r = owner.post(f"{owner.org}/shipments/{sid}/transitions", {"status": status})
        assert r.status_code == 200, r.text


def _fail(owner, sid):
    for status in ("picked_up", "out_for_delivery", "delivery_failed"):
        assert owner.post(f"{owner.org}/shipments/{sid}/transitions", {"status": status, "reason": "No answer"}).status_code == 200


def test_empty_organization_returns_null_ratios_not_errors(make_user):
    owner = make_user("Empty Analytics Org")
    ops = owner.get(f"{owner.org}/analytics/operations?period=last_7_days")
    assert ops.status_code == 200
    k = ops.json()["kpis"]
    assert k["total_shipments"]["current"] == 0
    for ratio_key in ("delivery_success_rate", "on_time_delivery_rate", "dispatch_completion_rate",
                      "courier_utilization", "avg_delivery_time_hours"):
        assert k[ratio_key]["current"] is None, ratio_key
    assert len(ops.json()["trend"]) == 7
    fin = owner.get(f"{owner.org}/analytics/finance?period=this_month").json()
    assert fin["summary"] == [] and fin["by_customer"] == []
    assert owner.get(f"{owner.org}/analytics/fleet").json()["couriers"] == []
    assert owner.get(f"{owner.org}/analytics/customers").json()["kpis"]["active_customers"]["current"] == 0


def test_operational_kpi_formulas(make_user):
    owner = make_user("KPI Org")
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    on_time, late, failed, open_ = (owner.create_shipment(expected_delivery_at=future),
                                    owner.create_shipment(expected_delivery_at=past),
                                    owner.create_shipment(), owner.create_shipment(expected_delivery_at=past))
    _deliver(owner, on_time["id"])
    _deliver(owner, late["id"])
    _fail(owner, failed["id"])
    owner.create_shipment(submit=False)          # drafts are excluded from totals
    k = owner.get(f"{owner.org}/analytics/operations?period=today").json()
    kp = k["kpis"]
    assert kp["total_shipments"]["current"] == 4
    assert kp["delivered_shipments"]["current"] == 2
    assert kp["delivery_attempts"]["current"] == 3
    assert kp["delivery_success_rate"]["current"] == round(2 / 3, 4)
    assert kp["failed_delivery_rate"]["current"] == round(1 / 3, 4)
    assert kp["on_time_delivery_rate"]["current"] == 0.5 and kp["on_time_sample"]["current"] == 2
    assert kp["avg_delivery_time_hours"]["current"] is not None
    assert k["snapshot"]["delayed_shipments"] == 1       # open_ is past its expected delivery
    assert k["snapshot"]["unassigned_shipments"] == 2    # open_ (created) + failed (delivery_failed)
    statuses = {r["status"]: r["count"] for r in k["status_breakdown"]}
    assert statuses == {"delivered": 2, "delivery_failed": 1, "created": 1}
    today_row = [d for d in k["trend"] if d["created"]]
    assert today_row and today_row[-1]["created"] == 4 and today_row[-1]["delivered"] == 2
    # Previous period (yesterday, same elapsed time) has no data: change_pct is undefined, not infinite.
    assert kp["total_shipments"]["previous"] == 0 and kp["total_shipments"]["change_pct"] is None


def test_financial_kpis_separate_billed_collected_outstanding_and_recognized(make_user):
    owner = make_user("Finance KPI Org")
    billing = setup_billing(owner)
    cid = billing["customer"]["id"]
    s1, s2 = owner.create_shipment(customer_id=cid), owner.create_shipment(customer_id=cid)
    inv = owner.post(f"{owner.org}/invoices", {"customer_id": cid}).json()
    inv = owner.post(f"{owner.org}/invoices/{inv['id']}/issue").json()
    owner.post(f"{owner.org}/payments", {"customer_id": cid, "method": "upi", "currency": "INR",
                                         "received_on": date.today().isoformat(), "amount_minor": 20_000,
                                         "allocations": [{"invoice_id": inv["id"], "amount_minor": 15_000}]},
               headers={"Idempotency-Key": f"kpi-{uuid.uuid4().hex}"})
    _deliver(owner, s1["id"])
    fin = owner.get(f"{owner.org}/analytics/finance?period=today").json()
    [row] = fin["summary"]
    assert row["currency"] == "INR"
    assert row["billed_minor"]["current"] == 2 * EXPRESS_TOTAL
    assert row["billed_net_minor"]["current"] == 2 * EXPRESS_SUBTOTAL
    assert row["collected_minor"]["current"] == 20_000           # cash received, incl. unapplied 5,000
    assert row["outstanding_minor"] == 2 * EXPRESS_TOTAL - 15_000  # invoice balance, as of today
    assert row["recognized_revenue_minor"]["current"] == EXPRESS_SUBTOTAL  # only s1 was delivered
    assert row["avg_shipment_revenue_minor"] == EXPRESS_SUBTOTAL
    assert fin["by_service"] == [{"service_type": "express", "currency": "INR", "billed_net_minor": 2 * EXPRESS_SUBTOTAL}]
    [cust] = fin["by_customer"]
    assert (cust["billed_minor"], cust["collected_minor"], cust["outstanding_minor"]) == (
        2 * EXPRESS_TOTAL, 20_000, 2 * EXPRESS_TOTAL - 15_000)
    assert fin["definitions"]["collected"].startswith("Payments received")
    trend_today = [d for d in fin["trend"] if d["billed"]]
    assert trend_today[-1]["billed"] == {"INR": 2 * EXPRESS_TOTAL} and trend_today[-1]["collected"] == {"INR": 20_000}


def test_customer_analytics(make_user):
    owner = make_user("Customer KPI Org")
    billing = setup_billing(owner)
    cid = billing["customer"]["id"]
    other = owner.post(f"{owner.org}/customers", {"name": "Second", "currency": "INR"}).json()
    for _ in range(3):
        owner.create_shipment(customer_id=cid)
    s = owner.create_shipment(customer_id=other["id"])
    _deliver(owner, s["id"])
    data = owner.get(f"{owner.org}/analytics/customers?period=today").json()
    assert data["kpis"]["active_customers"]["current"] == 2 and data["kpis"]["new_customers"]["current"] == 2
    assert data["kpis"]["returning_customers"]["current"] == 0
    top = data["top_by_volume"]
    assert [(t["customer_name"], t["shipments"]) for t in top][0] == (billing["customer"]["name"], 3)
    assert next(t for t in top if t["customer_id"] == other["id"])["delivery_success_rate"] == 1.0
    assert "billing" in data


def test_analytics_and_export_permissions(make_user):
    owner = make_user("Analytics Perm Org")
    ops, dispatcher, courier, finance = (make_user(None) for _ in range(4))
    owner.invite_and_join(ops, "operations_manager")
    owner.invite_and_join(dispatcher, "dispatcher")
    owner.invite_and_join(courier, "courier")
    owner.invite_and_join(finance, "finance_manager")
    assert ops.get(f"{ops.org}/analytics/operations").status_code == 200
    assert ops.get(f"{ops.org}/analytics/finance").status_code == 403          # no billing.view
    assert ops.get(f"{ops.org}/exports/invoices").status_code == 403
    assert ops.get(f"{ops.org}/exports/shipments").status_code == 200
    assert "billing" not in ops.get(f"{ops.org}/analytics/customers").json()
    for user in (dispatcher, courier):
        assert user.get(f"{user.org}/analytics/operations").status_code == 403
        assert user.get(f"{user.org}/exports/shipments").status_code == 403
    assert finance.get(f"{finance.org}/analytics/finance").status_code == 200
    assert finance.get(f"{finance.org}/exports/payments").status_code == 200
    assert finance.get(f"{finance.org}/exports/customers").status_code == 200
    assert owner.get(f"{owner.org}/exports/secrets").status_code == 404
    assert owner.get(f"{owner.org}/analytics/operations?period=custom&start_date=2026-02-01&end_date=2026-01-01").status_code == 422


def test_exports_are_tenant_scoped_and_formula_safe(make_user):
    a, b = make_user("Export Tenant A"), make_user("Export Tenant B")
    mine = a.create_shipment(reference="=HYPERLINK(\"http://evil\")")
    theirs = b.create_shipment()
    r = a.get(f"{a.org}/exports/shipments?period=today")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert [row["tracking_number"] for row in rows] == [mine["tracking_number"]]
    assert theirs["tracking_number"] not in r.text
    assert rows[0]["reference"].startswith("'=")          # spreadsheet formula injection neutralised
    # Analytics never mix tenants either.
    assert b.get(f"{b.org}/analytics/operations?period=today").json()["kpis"]["total_shipments"]["current"] == 1
    assert b.get(f"{a.org}/exports/shipments").status_code == 404


def test_fleet_analytics_use_planned_route_distance(make_user):
    from test_delivery_operations import Run
    run = Run(make_user)
    run.act("start_run")
    for s in run.shipments:
        run.complete_pickup(s)
        run.deliver(s)
    run.act("return_to_depot")
    owner = run.owner
    data = owner.get(f"{owner.org}/analytics/fleet?period=today").json()
    [courier] = data["couriers"]
    assert courier["deliveries_completed"] == 2 and courier["delivery_success_rate"] == 1.0
    assert courier["completed_dispatches"] == 1 and courier["planned_distance_km"] > 0
    assert "no GPS" in data["distance_basis"]
    ops = owner.get(f"{owner.org}/analytics/operations?period=today").json()["kpis"]
    assert ops["dispatch_completion_rate"]["current"] == 1.0
    assert ops["avg_route_distance_km"]["current"] == courier["planned_distance_km"]
    assert ops["courier_utilization"]["current"] == 1.0
