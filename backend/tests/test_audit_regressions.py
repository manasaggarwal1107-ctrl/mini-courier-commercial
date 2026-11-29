"""Full-system audit: reproductions of defects found by code review (each failed before its fix)."""
from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.services.email import CapturingMailer
from app.services.jobs import run_once


class _Hits:
    target: list = []
    redirector: list = []


def _server(handler_cls):
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_webhook_delivery_never_follows_redirects(make_user, app, code):
    """AUD-SEC-01: a redirect could send the signed payload (or a request) to an unvalidated address."""
    _Hits.target, _Hits.redirector = [], []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            _Hits.target.append(self.path); self.send_response(200); self.end_headers()
        do_POST = do_GET

        def log_message(self, *a):
            pass
    target = _server(Target)

    class Redirector(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            _Hits.redirector.append(self.path)
            self.send_response(code)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/internal-metadata")
            self.end_headers()

        def log_message(self, *a):
            pass
    redirector = _server(Redirector)
    try:
        owner = make_user("Redirect Hook Org")
        hook = owner.post(f"{owner.org}/webhooks", {"url": f"http://127.0.0.1:{redirector.server_port}/hook",
                                                     "events": ["shipment.created"]}).json()
        owner.create_shipment()
        run_once(app.state.services.sessions, CapturingMailer())
        assert _Hits.redirector == ["/hook"]
        assert _Hits.target == []                                     # redirect NOT followed
        d = owner.get(f"{owner.org}/webhooks/{hook['id']}/deliveries").json()["items"][0]
        assert d["status"] == "failed" and d["response_status"] == code and "redirect" in (d["error"] or "")
    finally:
        target.shutdown(); redirector.shutdown()


@pytest.mark.parametrize("path", ["/api/v1/auth/login", "/api/v1/parcels"])
def test_deeply_nested_json_is_a_client_error_not_a_500(make_user, app, path):
    """AUD-API-01: recursion while decoding a hostile body must be a 400, never an internal error."""
    user = make_user("Nested JSON Org")
    body = "[" * 100_000 + "]" * 100_000                            # 200 KB, below the body cap
    r = user.request("POST", path, content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_json", r.text


def test_shipment_creation_retry_with_idempotency_key_creates_and_meters_once(make_user, app):
    """AUD-API-02: integrator retries created duplicate shipments (and duplicate billable usage)."""
    from api_support import shipment_payload
    from app.api.framework import utcnow
    from app.db.tenancy import tenant_sessionmaker
    from app.services.commercial import usage_total
    owner = make_user("Idem Shipment Org")
    key = f"create-{uuid.uuid4().hex}"
    body = shipment_payload(reference="PO-1")
    first = owner.post(f"{owner.org}/shipments", body, headers={"Idempotency-Key": key})
    again = owner.post(f"{owner.org}/shipments", body, headers={"Idempotency-Key": key})
    assert first.status_code == again.status_code == 201
    assert again.json()["id"] == first.json()["id"] and again.headers.get("idempotent-replayed") == "true"
    assert owner.post(f"{owner.org}/shipments", shipment_payload(reference="PO-2"),
                      headers={"Idempotency-Key": key}).status_code == 422          # same key, different request
    assert owner.get(f"{owner.org}/shipments").json()["pagination"]["total"] == 1
    month = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with tenant_sessionmaker(app.state.services.sessions, uuid.UUID(owner.org_id))() as db:
        assert usage_total(db, uuid.UUID(owner.org_id), "shipments", month) == 1
    owner.create_shipment(); owner.create_shipment()                                # no key: behaviour unchanged
    assert owner.get(f"{owner.org}/shipments").json()["pagination"]["total"] == 3


def test_tracking_check_character_known_limitation_is_explicit():
    """Documents (does not hide) the check-character weakness: weights (i+1) mod 32 share factors
    with 32, so some single substitutions at even-weight positions are NOT detected. The algorithm
    is deliberately unchanged because issued tracking numbers must stay valid (TECHNICAL_DEBT.md)."""
    from app.domain.lifecycle import _TRACKING_ALPHABET as A, new_tracking_number, tracking_number_valid
    n = new_tracking_number()
    undetected_by_position = {}
    for pos in range(2, 13):
        misses = sum(1 for c in A if c != n[pos] and tracking_number_valid(n[:pos] + c + n[pos + 1:]))
        undetected_by_position[pos] = misses
    odd_weight = [p for p in range(2, 13) if (p - 1) % 2 == 1]          # body index p-2, weight p-1
    assert all(undetected_by_position[p] == 0 for p in odd_weight)        # always detected
    assert undetected_by_position[9] == 7                                 # weight 8: 7 of 31 substitutions pass
    assert sum(undetected_by_position.values()) > 0                       # the weakness is real and known
