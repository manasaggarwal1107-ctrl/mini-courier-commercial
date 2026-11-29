"""Phase 09: pricing snapshots, invoices, numbering, credit notes, payments, allocations, isolation."""
import threading
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, text

from api_support import (EXPRESS_SUBTOTAL, EXPRESS_TAX, EXPRESS_TOTAL, ApiUser, setup_billing, shipment_payload)


def _pay(user, body, key=None):
    return user.post(f"{user.org}/payments", body, headers={"Idempotency-Key": key or f"pay-{uuid.uuid4().hex}"})


def _billed_shipment(owner, billing, **extra):
    return owner.create_shipment(customer_id=billing["customer"]["id"], **extra)


def _invoice(owner, billing, n=1):
    shipments = [_billed_shipment(owner, billing) for _ in range(n)]
    r = owner.post(f"{owner.org}/invoices", {"customer_id": billing["customer"]["id"]})
    assert r.status_code == 201, r.text
    issued = owner.post(f"{owner.org}/invoices/{r.json()['id']}/issue")
    assert issued.status_code == 200, issued.text
    return issued.json(), shipments


def test_confirmed_shipment_gets_an_immutable_pricing_snapshot(make_user):
    owner = make_user("Pricing Org")
    billing = setup_billing(owner)
    s = _billed_shipment(owner, billing)
    [charge] = owner.get(f"{owner.org}/shipments/{s['id']}/charges").json()["items"]
    assert charge["status"] == "active" and charge["currency"] == "INR"
    assert (charge["actual_weight_g"], charge["volumetric_weight_g"], charge["chargeable_weight_g"]) == (2500, 1200, 2500)
    assert charge["subtotal_minor"] == EXPRESS_SUBTOTAL and charge["tax_minor"] == EXPRESS_TAX
    assert [t["name"] for t in charge["tax_breakdown"]] == ["CGST", "SGST"]
    assert charge["rate_card_snapshot"]["per_step_minor"] == 2000
    # Changing prices means a NEW card; deactivating the old one never rewrites the snapshot.
    owner.patch(f"{owner.org}/rate-cards/{billing['card']['id']}", {"active": False, "version": 1})
    assert owner.get(f"{owner.org}/shipments/{s['id']}/charges").json()["items"][0]["subtotal_minor"] == EXPRESS_SUBTOTAL
    # Drafts and requests are not priced; no matching card leaves the shipment unpriced, not failed.
    draft = owner.create_shipment(customer_id=billing["customer"]["id"], submit=False)
    assert owner.get(f"{owner.org}/shipments/{draft['id']}/charges").json()["items"] == []
    std = owner.create_shipment(customer_id=billing["customer"]["id"], service_type="standard")
    assert owner.get(f"{owner.org}/shipments/{std['id']}/charges").json()["items"] == []
    q = owner.post(f"{owner.org}/pricing/quote", {"shipment_id": std["id"]})
    assert q.status_code == 422 and q.json()["error"]["code"] == "no_rate_card"


def test_volumetric_weight_drives_chargeable_weight(make_user):
    owner = make_user("Volumetric Org")
    billing = setup_billing(owner)
    big_light = shipment_payload(customer_id=billing["customer"]["id"], parcels=[
        {"package_type": "box", "weight_kg": "1", "length_cm": "60", "width_cm": "50", "height_cm": "40"}])
    s = owner.post(f"{owner.org}/shipments", big_light).json()
    [charge] = owner.get(f"{owner.org}/shipments/{s['id']}/charges").json()["items"]
    assert charge["volumetric_weight_g"] == 24_000 and charge["chargeable_weight_g"] == 24_000
    assert charge["subtotal_minor"] == 5000 + 47 * 2000   # (24 kg - 0.5 kg) / 0.5 kg = 47 steps


def test_customer_specific_and_zone_rate_cards_take_precedence(make_user):
    owner = make_user("Rate Precedence Org")
    billing = setup_billing(owner)
    zone = owner.post(f"{owner.org}/pricing-zones", {"code": "DEL", "name": "Delhi",
                                                    "rules": [{"country_code": "IN", "city": "Delhi"}]}).json()
    owner.post(f"{owner.org}/rate-cards", {"name": "Delhi zone", "service_type": "express", "currency": "INR",
                                           "base_fee_minor": 3000, "zone_id": zone["id"]})
    s1 = owner.create_shipment()
    assert owner.get(f"{owner.org}/shipments/{s1['id']}/charges").json()["items"][0]["zone_code"] == "DEL"
    assert owner.get(f"{owner.org}/shipments/{s1['id']}/charges").json()["items"][0]["subtotal_minor"] == 3000
    owner.post(f"{owner.org}/rate-cards", {"name": "Acme contract", "service_type": "express", "currency": "INR",
                                           "base_fee_minor": 999, "customer_id": billing["customer"]["id"]})
    s2 = _billed_shipment(owner, billing)
    assert owner.get(f"{owner.org}/shipments/{s2['id']}/charges").json()["items"][0]["subtotal_minor"] == 999


def test_invoice_lifecycle_numbering_and_totals(make_user):
    owner = make_user("Invoice Org")
    billing = setup_billing(owner)
    for _ in range(2):
        _billed_shipment(owner, billing)
    pending = owner.get(f"{owner.org}/billing/uninvoiced?customer_id={billing['customer']['id']}").json()["items"]
    assert len(pending) == 2
    draft = owner.post(f"{owner.org}/invoices", {"customer_id": billing["customer"]["id"]}).json()
    assert draft["status"] == "draft" and draft["number"] is None
    assert draft["subtotal_minor"] == 2 * EXPRESS_SUBTOTAL and draft["tax_minor"] == 2 * EXPRESS_TAX
    assert draft["total_minor"] == draft["balance_minor"] == 2 * EXPRESS_TOTAL
    assert {t["name"]: t["tax_minor"] for t in draft["tax_summary"]} == {"CGST": EXPRESS_TAX, "SGST": EXPRESS_TAX}
    # Charges are reserved by the draft.
    again = owner.post(f"{owner.org}/invoices", {"customer_id": billing["customer"]["id"]})
    assert again.status_code == 409 and again.json()["error"]["code"] == "nothing_to_invoice"
    issued = owner.post(f"{owner.org}/invoices/{draft['id']}/issue").json()
    year = date.today().year
    assert issued["status"] == "issued" and issued["number"] == f"INV-{year}-00001"
    assert issued["due_date"] == (date.fromisoformat(issued["issue_date"]) + timedelta(days=15)).isoformat()
    assert issued["billing_snapshot"]["customer"]["tax_id"] == "07AAAAA0000A1Z5"
    second, _ = _invoice(owner, billing)
    assert second["number"] == f"INV-{year}-00002"
    # Issued invoices are frozen.
    assert owner.post(f"{owner.org}/invoices/{draft['id']}/issue").status_code == 409
    assert owner.delete(f"{owner.org}/invoices/{draft['id']}").status_code == 409
    pdf = owner.get(f"{owner.org}/invoices/{draft['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_partial_payment_overpayment_allocation_and_refund(make_user):
    owner = make_user("Payment Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    cid = billing["customer"]["id"]
    r = _pay(owner, {"customer_id": cid, "method": "bank_transfer", "reference": "UTR123", "currency": "INR",
                     "received_on": date.today().isoformat(), "amount_minor": 10_000,
                     "allocations": [{"invoice_id": inv["id"], "amount_minor": 10_000}]})
    assert r.status_code == 201, r.text
    assert r.json()["source"] == "manual" and r.json()["unapplied_minor"] == 0
    after = owner.get(f"{owner.org}/invoices/{inv['id']}").json()
    assert after["status"] == "partially_paid" and after["balance_minor"] == EXPRESS_TOTAL - 10_000
    # Overpayment: 20,000 received, only the balance is allocated; the rest stays unapplied.
    over = _pay(owner, {"customer_id": cid, "method": "upi", "currency": "INR",
                        "received_on": date.today().isoformat(), "amount_minor": 20_000,
                        "allocations": [{"invoice_id": inv["id"], "amount_minor": after["balance_minor"]}]}).json()
    assert over["unapplied_minor"] == 20_000 - after["balance_minor"]
    paid = owner.get(f"{owner.org}/invoices/{inv['id']}").json()
    assert paid["status"] == "paid" and paid["balance_minor"] == 0 and paid["amount_paid_minor"] == EXPRESS_TOTAL
    # Allocating the unapplied amount to a paid invoice is refused; to a new invoice it works.
    bad = owner.post(f"{owner.org}/payments/{over['id']}/allocations",
                     {"allocations": [{"invoice_id": inv["id"], "amount_minor": 1}]})
    assert bad.status_code == 409
    inv2, _ = _invoice(owner, billing)
    ok = owner.post(f"{owner.org}/payments/{over['id']}/allocations",
                    {"allocations": [{"invoice_id": inv2["id"], "amount_minor": 1000}]})
    assert ok.status_code == 200 and ok.json()["unapplied_minor"] == over["unapplied_minor"] - 1000
    too_much = owner.post(f"{owner.org}/payments/{over['id']}/refunds", {
        "amount_minor": ok.json()["unapplied_minor"] + 1, "refunded_on": date.today().isoformat(),
        "method": "bank_transfer", "reason": "Overpaid"})
    assert too_much.status_code == 409
    refund = owner.post(f"{owner.org}/payments/{over['id']}/refunds", {
        "amount_minor": ok.json()["unapplied_minor"], "refunded_on": date.today().isoformat(),
        "method": "bank_transfer", "reason": "Overpaid"})
    assert refund.status_code == 201 and refund.json()["unapplied_minor"] == 0
    assert owner.post(f"{owner.org}/payments/{over['id']}/void", {"reason": "x"}).status_code == 409


def test_over_allocation_and_currency_mismatch_are_rejected(make_user):
    owner = make_user("Allocation Rules Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    cid = billing["customer"]["id"]
    base = {"customer_id": cid, "method": "cash", "currency": "INR", "received_on": date.today().isoformat()}
    r = _pay(owner, {**base, "amount_minor": 100, "allocations": [{"invoice_id": inv["id"], "amount_minor": 200}]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "over_allocation"
    r = _pay(owner, {**base, "amount_minor": 10**9, "allocations": [{"invoice_id": inv["id"],
                                                                      "amount_minor": EXPRESS_TOTAL + 1}]})
    assert r.status_code == 409
    r = _pay(owner, {**base, "currency": "USD", "amount_minor": 100})
    assert r.status_code == 409 and r.json()["error"]["code"] == "currency_mismatch"
    future = _pay(owner, {**base, "amount_minor": 100, "received_on": (date.today() + timedelta(days=5)).isoformat()})
    assert future.status_code == 422
    # No invoice changed.
    assert owner.get(f"{owner.org}/invoices/{inv['id']}").json()["balance_minor"] == EXPRESS_TOTAL


def test_payment_creation_is_idempotent(make_user):
    owner = make_user("Idempotent Payment Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    body = {"customer_id": billing["customer"]["id"], "method": "cheque", "currency": "INR",
            "received_on": date.today().isoformat(), "amount_minor": 5000,
            "allocations": [{"invoice_id": inv["id"], "amount_minor": 5000}]}
    first, again = _pay(owner, body, "pay-fixed-key-1"), _pay(owner, body, "pay-fixed-key-1")
    assert first.status_code == again.status_code == 201 and first.json()["id"] == again.json()["id"]
    assert again.headers["idempotent-replayed"] == "true"
    assert owner.get(f"{owner.org}/invoices/{inv['id']}").json()["amount_paid_minor"] == 5000
    assert _pay(owner, {**body, "amount_minor": 6000}, "pay-fixed-key-1").status_code == 422
    missing = owner.post(f"{owner.org}/payments", body)
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "idempotency_key_required"


def test_credit_notes_reduce_balance_with_proportional_tax(make_user):
    owner = make_user("Credit Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    r = owner.post(f"{owner.org}/invoices/{inv['id']}/credit-notes", {"amount_minor": 5000, "reason": "Late delivery"})
    assert r.status_code == 201, r.text
    note = r.json()["credit_note"]
    assert note["number"].startswith("CN-") and note["subtotal_minor"] + note["tax_minor"] == 5000
    assert note["tax_minor"] == round(5000 * EXPRESS_TAX / EXPRESS_TOTAL)
    inv_after = r.json()["invoice"]
    assert inv_after["amount_credited_minor"] == 5000 and inv_after["status"] == "partially_paid"
    assert owner.post(f"{owner.org}/invoices/{inv['id']}/credit-notes",
                      {"amount_minor": EXPRESS_TOTAL, "reason": "x"}).status_code == 409
    full = owner.post(f"{owner.org}/invoices/{inv['id']}/credit-notes", {"full_balance": True, "reason": "Waived"})
    assert full.json()["invoice"]["balance_minor"] == 0 and full.json()["invoice"]["status"] == "paid"


def test_void_releases_charges_and_payment_void_reverses_allocations(make_user):
    owner = make_user("Void Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    assert owner.post(f"{owner.org}/invoices/{inv['id']}/void", {"reason": "Wrong customer"}).json()["status"] == "void"
    assert len(owner.get(f"{owner.org}/billing/uninvoiced").json()["items"]) == 1
    reissued = owner.post(f"{owner.org}/invoices", {"customer_id": billing["customer"]["id"]}).json()
    reissued = owner.post(f"{owner.org}/invoices/{reissued['id']}/issue").json()
    pay = _pay(owner, {"customer_id": billing["customer"]["id"], "method": "cash", "currency": "INR",
                       "received_on": date.today().isoformat(), "amount_minor": EXPRESS_TOTAL,
                       "allocations": [{"invoice_id": reissued["id"], "amount_minor": EXPRESS_TOTAL}]}).json()
    assert owner.get(f"{owner.org}/invoices/{reissued['id']}").json()["status"] == "paid"
    assert owner.post(f"{owner.org}/invoices/{reissued['id']}/void", {"reason": "x"}).status_code == 409
    voided = owner.post(f"{owner.org}/payments/{pay['id']}/void", {"reason": "Bounced cheque"})
    assert voided.status_code == 200 and voided.json()["status"] == "void"
    assert voided.json()["allocations"][0]["status"] == "reversed"
    back = owner.get(f"{owner.org}/invoices/{reissued['id']}").json()
    assert back["status"] == "issued" and back["balance_minor"] == EXPRESS_TOTAL


def test_finance_permissions(make_user):
    owner = make_user("Finance Perm Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    finance, dispatcher, courier, viewer = (make_user(None) for _ in range(4))
    owner.invite_and_join(finance, "finance_manager")
    owner.invite_and_join(dispatcher, "dispatcher")
    owner.invite_and_join(courier, "courier")
    owner.invite_and_join(viewer, "viewer")
    assert finance.get(f"{finance.org}/invoices/{inv['id']}").status_code == 200
    assert _pay(finance, {"customer_id": billing["customer"]["id"], "method": "cash", "currency": "INR",
                          "received_on": date.today().isoformat(), "amount_minor": 100}).status_code == 201
    for user in (dispatcher, courier, viewer):
        assert user.get(f"{user.org}/invoices").status_code == 403
        assert user.get(f"{user.org}/payments").status_code == 403
        assert user.get(f"{user.org}/invoices/{inv['id']}/pdf").status_code == 403
    assert dispatcher.post(f"{dispatcher.org}/rate-cards", {"name": "x", "service_type": "express",
                                                            "currency": "INR"}).status_code == 403


def test_finance_records_are_tenant_isolated(make_user):
    a, b = make_user("Fin Tenant A"), make_user("Fin Tenant B")
    billing_a = setup_billing(a)
    inv, shipments = _invoice(a, billing_a)
    billing_b = setup_billing(b)
    org = b.org
    assert b.get(f"{org}/invoices/{inv['id']}").status_code == 404
    assert b.get(f"{org}/invoices/{inv['id']}/pdf").status_code == 404
    assert b.post(f"{org}/invoices/{inv['id']}/credit-notes", {"full_balance": True, "reason": "x"}).status_code == 404
    assert b.get(f"{org}/shipments/{shipments[0]['id']}/charges").status_code == 404
    assert b.post(f"{org}/invoices", {"customer_id": billing_a["customer"]["id"]}).status_code == 404
    r = _pay(b, {"customer_id": billing_b["customer"]["id"], "method": "cash", "currency": "INR",
                 "received_on": date.today().isoformat(), "amount_minor": 100,
                 "allocations": [{"invoice_id": inv["id"], "amount_minor": 100}]})
    assert r.status_code == 404
    assert inv["id"] not in str(b.get(f"{org}/invoices").json())
    assert b.post(f"{org}/rate-cards", {"name": "x", "service_type": "express", "currency": "INR",
                                        "tax_rate_id": billing_a["tax"]["id"]}).status_code == 404


def test_issued_invoices_are_immutable_in_postgres(make_user, is_postgres, database_url):
    if not is_postgres:
        pytest.skip("Financial history triggers exist on PostgreSQL only")
    owner = make_user("Immutable Invoice Org")
    billing = setup_billing(owner)
    inv, _ = _invoice(owner, billing)
    engine = create_engine(database_url)
    try:
        for stmt in ("UPDATE invoices SET total_minor = 1, subtotal_minor = 1, tax_minor = 0, balance_minor = 1 "
                     "WHERE id = :id",
                     "DELETE FROM invoices WHERE id = :id",
                     "UPDATE invoice_lines SET description = 'x' WHERE invoice_id = :id",
                     "DELETE FROM invoice_lines WHERE invoice_id = :id",
                     "UPDATE shipment_charges SET subtotal_minor = 1 WHERE invoice_id = :id"):
            with engine.connect() as conn:
                # RLS: scope to the owning tenant so the statement reaches the row and the trigger.
                conn.execute(text("SELECT set_config('app.organization_id', :o, true)"), {"o": owner.org_id})
                with pytest.raises(Exception, match="immutable|cannot be deleted"):
                    conn.execute(text(stmt), {"id": inv["id"]})
    finally:
        engine.dispose()


def test_concurrent_invoice_issue_allocates_unique_sequential_numbers(make_user, is_postgres, app):
    if not is_postgres:
        pytest.skip("Concurrency semantics are verified on PostgreSQL (SQLite serialises all writers)")
    owner = make_user("Concurrent Numbering Org")
    billing = setup_billing(owner)
    drafts = []
    for _ in range(4):
        _billed_shipment(owner, billing)
        drafts.append(owner.post(f"{owner.org}/invoices", {"customer_id": billing["customer"]["id"]}).json())
    barrier = threading.Barrier(len(drafts))
    numbers: list[str] = []

    def worker(draft):
        client = ApiUser(app)
        client.client.cookies = owner.client.cookies
        client.org_id = owner.org_id
        barrier.wait()
        r = client.post(f"{owner.org}/invoices/{draft['id']}/issue")
        assert r.status_code == 200, r.text
        numbers.append(r.json()["number"])

    threads = [threading.Thread(target=worker, args=(d,)) for d in drafts]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    year = date.today().year
    assert sorted(numbers) == [f"INV-{year}-{n:05d}" for n in range(1, 5)]


def test_webhook_signature_verifier_and_no_live_gateway(make_user):
    from app.payments import verify_webhook_signature
    import hashlib
    import hmac
    payload, ts = b'{"id":"evt_1"}', "1700000000"
    sig = hmac.new(b"secret", b"1700000000." + payload, hashlib.sha256).hexdigest()
    assert verify_webhook_signature("secret", payload, sig, ts, now=1700000100)
    assert not verify_webhook_signature("secret", payload, sig, ts, now=1700000400)        # replay window
    assert not verify_webhook_signature("other", payload, sig, ts, now=1700000100)
    assert not verify_webhook_signature("secret", payload + b" ", sig, ts, now=1700000100)
    anon = make_user(None)
    r = anon.post("/api/v1/webhooks/payments/stripe", {"type": "payment_intent.succeeded"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "payment_provider_not_configured"
