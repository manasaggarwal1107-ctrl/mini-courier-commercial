"""Synthetic, idempotent demonstration data for a LOCAL Mini Courier server (zero cost).

    python scripts/local_demo.py [--base-url http://127.0.0.1:8000]

Normally run through scripts/local-demo.ps1, which also sets the variables below.
Everything goes through the real HTTP API (authentication, CSRF, RBAC, plan limits, RLS under
the restricted runtime role), so the demo exercises the product rather than bypassing it.

Safety:
* refuses any base URL that is not loopback, and any server whose readiness check fails;
* only ever creates or reads its own clearly labelled records: the organization
  "Demo Swift Couriers (synthetic)" and users "*@demo.mini-courier.test" (``.test`` is a
  reserved, non-routable domain). Existing users and organizations are never modified or deleted;
* idempotent: every step looks for its own record first (natural keys / idempotency keys) and
  only creates what is missing, so re-running never duplicates anything;
* never prints passwords, tokens or cookies.

Environment:
  COURIER_DEMO_PASSWORD   password for every demo account (default: the documented demo-only
                          password in docs/development/LOCAL_DEMONSTRATION_GUIDE.md)
  COURIER_DEV_OUTBOX_DIR  the server's development outbox (invitation links are read from it)
  COURIER_DEMO_PLATFORM_GRANT=1  set by local-demo.ps1 after it granted platform-admin to the
                          demo operator with scripts/platform_admin.py (owner role, loopback only)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email import message_from_bytes, policy
from http.cookiejar import CookieJar
from pathlib import Path

ORG_NAME = "Demo Swift Couriers (synthetic)"
DOMAIN = "demo.mini-courier.test"
DEFAULT_PASSWORD = "demo-only local password 2026"
ACCOUNTS = {
    "owner": ("owner", "Demo Owner"),
    "dispatcher": ("dispatcher", "Demo Dispatcher"),
    "courier": ("courier", "Demo Courier Ravi"),
    "viewer": ("viewer", "Demo Viewer"),
    "customer": ("customer", "Demo Customer Admin"),
    "platform": ("platform", "Demo Platform Operator"),
}
HUB = {"lat": 28.6139, "lon": 77.2090}
STOPS = {  # synthetic Delhi-area recipients (no real people or addresses)
    "DEMO-001": ("Demo Recipient A", "101 Sample Lane", "Delhi", "110001", 28.6304, 77.2177),
    "DEMO-002": ("Demo Recipient B", "202 Example Road", "Delhi", "110005", 28.6519, 77.1909),
    "DEMO-003": ("Demo Recipient C", "303 Placeholder Marg", "Delhi", "110016", 28.5494, 77.2001),
    "DEMO-004": ("Demo Recipient D", "404 Fictional Street", "Delhi", "110019", 28.5355, 77.2410),
    "DEMO-005": ("Demo Recipient E", "505 Test Avenue", "Noida", "201301", 28.5706, 77.3272),
}


def email(key: str) -> str:
    return f"{ACCOUNTS[key][0]}@{DOMAIN}"


class DemoError(RuntimeError):
    pass


class Session:
    """One browser-like session: cookie jar, CSRF header, Origin, selected organization."""

    def __init__(self, base: str, label: str) -> None:
        self.base, self.label = base.rstrip("/"), label
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.org_id: str | None = None
        self.me: dict = {}

    def _cookie(self, name: str) -> str | None:
        return next((c.value for c in self.jar if c.name == name), None)

    def call(self, method: str, path: str, body=None, *, headers=None, expect=(200, 201, 202)):
        url = path if path.startswith("http") else self.base + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            req.add_header("Origin", self.base)
            token = self._cookie("mc_csrf")
            if token:
                req.add_header("X-CSRF-Token", token)
        if self.org_id:
            req.add_header("X-Organization-Id", self.org_id)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with self.opener.open(req, timeout=60) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"raw": raw[:200].decode(errors="replace")}
        if expect is not None and status not in expect:
            code = (payload.get("error") or {}).get("code") if isinstance(payload, dict) else None
            raise DemoError(f"{self.label}: {method} {path.split('?')[0]} -> HTTP {status} {code or ''}".strip())
        return status, payload

    def get(self, path, **kw):
        return self.call("GET", path, **kw)[1]

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body if body is not None else {}, **kw)[1]

    @property
    def org(self) -> str:
        return f"/api/v1/organizations/{self.org_id}"


# --------------------------------------------------------------------------- helpers
def step(text: str) -> None:
    print(f"  - {text}")


def outbox_token(outbox: Path | None, to: str) -> str:
    if outbox is None or not outbox.is_dir():
        raise DemoError("the server emailed the invitation but COURIER_DEV_OUTBOX_DIR is not readable here")
    for path in sorted(outbox.glob("*.eml"), reverse=True):
        msg = message_from_bytes(path.read_bytes(), policy=policy.default)
        found = re.search(r"Accept: \S*-invite\?token=([A-Za-z0-9_\-]+)", msg.get_content()) if msg["To"] == to else None
        if found:                     # staff (#/accept-invite) and portal (#/portal-invite) invitations
            return found.group(1)
    raise DemoError(f"no invitation email for {to} in the development outbox")


def invitation_token(response: dict, outbox: Path | None) -> str:
    if response.get("accept_path"):
        return response["accept_path"].split("token=")[1]
    if response.get("email_delivery") == "dev_outbox":
        return outbox_token(outbox, response["invitation"]["email"])
    raise DemoError(f"invitation delivery is '{response.get('email_delivery')}': the demo needs the local outbox "
                    "(run it through scripts/local-demo.ps1 against scripts/local-up.ps1)")


def items(payload) -> list:
    return payload.get("items", []) if isinstance(payload, dict) else payload


def address(name, line1, city, postal, lat, lon, region="Delhi"):
    return {"contact_name": name, "phone": "+91 90000 00000", "line1": line1, "city": city, "region": region,
            "postal_code": postal, "country_code": "IN", "latitude": f"{lat:.6f}", "longitude": f"{lon:.6f}"}


HUB_ADDRESS = address("Demo Hub Desk", "1 Demo Hub Road", "New Delhi", "110001", HUB["lat"], HUB["lon"])


def shipment_body(ref: str, customer_id: str, *, submit: bool = True) -> dict:
    name, line1, city, postal, lat, lon = STOPS[ref]
    body = {"reference": ref, "customer_id": customer_id, "sender": HUB_ADDRESS,
            "recipient": address(name, line1, city, postal, lat, lon,
                                 region="Uttar Pradesh" if city == "Noida" else "Delhi"),
            "service_type": "express", "priority": "high" if ref in {"DEMO-001", "DEMO-003"} else "normal",
            "parcels": [{"package_type": "box", "weight_kg": "2.5", "length_cm": "30", "width_cm": "20",
                         "height_cm": "10", "fragile": ref == "DEMO-001", "description": "Synthetic demo parcel"}],
            "submit": submit}
    return body


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- seed
def ensure_account(base: str, key: str, password: str, *, organization: str | None = None) -> Session:
    s = Session(base, key)
    status, me = s.call("POST", "/api/v1/auth/login", {"email": email(key), "password": password}, expect=None)
    if status == 200:
        s.me = me
        return s
    if status not in (400, 401):
        raise DemoError(f"{key}: login -> HTTP {status}")
    body = {"email": email(key), "full_name": ACCOUNTS[key][1], "password": password}
    if organization:
        body["organization_name"] = organization
    status, me = s.call("POST", "/api/v1/auth/register", body, expect=None)
    if status == 409:
        raise DemoError(f"{email(key)} already exists with a different password; set COURIER_DEMO_PASSWORD "
                        "to the password used when the demo was first seeded")
    if status != 201:
        raise DemoError(f"{key}: register -> HTTP {status}")
    s.me = me
    step(f"registered {email(key)}")
    return s


def select_org(s: Session) -> bool:
    for m in s.me.get("memberships", []):
        if m["organization"]["name"] == ORG_NAME:
            s.org_id = m["organization"]["id"]
            return True
    return False


def seed(base: str, password: str, outbox: Path | None, platform_granted: bool) -> dict:
    report: dict = {"accounts": {k: email(k) for k in ACCOUNTS}}
    print("1. Organization, authentication, membership and roles")
    owner = ensure_account(base, "owner", password, organization=ORG_NAME)
    if not select_org(owner):
        org = owner.post("/api/v1/organizations", {"name": ORG_NAME})
        owner.me = owner.get("/api/v1/auth/me")
        if not select_org(owner):
            raise DemoError(f"could not create the demo organization ({org.get('id', '?')})")
        step(f"created organization '{ORG_NAME}'")
    report["organization_id"] = owner.org_id
    members = {m["user"]["email"]: m for m in items(owner.get(f"{owner.org}/members?limit=200"))}
    sessions = {"owner": owner}
    for key, role in (("dispatcher", "dispatcher"), ("courier", "courier"), ("viewer", "viewer")):
        user = ensure_account(base, key, password)
        if email(key) not in members:
            inv = owner.post(f"{owner.org}/invitations", {"email": email(key), "role": role})
            user.post("/api/v1/invitations/accept", {"token": invitation_token(inv, outbox)})
            step(f"{email(key)} joined as {role}")
        user.me = user.get("/api/v1/auth/me")
        select_org(user)
        sessions[key] = user
    roles = {m["user"]["email"]: m["role"] for m in items(owner.get(f"{owner.org}/members?limit=200"))}
    report["roles"] = roles

    print("2. Billing set-up, customer and customer-portal account")
    tax = next((t for t in items(owner.get(f"{owner.org}/tax-rates")) if t.get("code") == "DEMO-GST18"), None)
    if tax is None:
        tax = owner.post(f"{owner.org}/tax-rates", {"code": "DEMO-GST18", "name": "GST 18% (demo)", "components": [
            {"name": "CGST", "rate_bps": 900}, {"name": "SGST", "rate_bps": 900}]})
        step("created tax rate DEMO-GST18")
    if not any(c.get("name") == "Demo express" for c in items(owner.get(f"{owner.org}/rate-cards"))):
        owner.post(f"{owner.org}/rate-cards", {"name": "Demo express", "service_type": "express", "currency": "INR",
                                               "base_fee_minor": 5000, "included_weight_g": 500, "weight_step_g": 500,
                                               "per_step_minor": 2000, "fragile_surcharge_minor": 1500,
                                               "tax_rate_id": tax["id"]})
        step("created rate card 'Demo express'")
    customer = next((c for c in items(owner.get(f"{owner.org}/customers?q=Demo%20Retail&limit=100"))
                     if c.get("name") == "Demo Retail (synthetic)"), None)
    if customer is None:
        customer = owner.post(f"{owner.org}/customers", {
            "name": "Demo Retail (synthetic)", "currency": "INR", "email": f"billing@{DOMAIN}", "payment_terms_days": 15,
            "billing_line1": "9 Demo Market", "billing_city": "Delhi", "billing_country_code": "IN"})
        step("created customer 'Demo Retail (synthetic)'")
    cid = customer["id"]
    portal_user = ensure_account(base, "customer", password)
    detail = owner.get(f"{owner.org}/customers/{cid}")
    if email("customer") not in [a["email"] for a in detail.get("portal_accounts", [])]:
        inv = owner.post(f"{owner.org}/customers/{cid}/invitations", {"email": email("customer"), "role": "customer_admin"})
        portal_user.post("/api/v1/portal/invitations/accept", {"token": invitation_token(inv, outbox)})
        step(f"{email('customer')} can now use the customer portal")
    portal = f"/api/v1/portal/{owner.org_id}"

    print("3. Fleet: couriers, vehicles, depot")
    courier_user_id = sessions["courier"].me["user"]["id"]
    couriers = items(owner.get(f"{owner.org}/couriers?limit=100"))
    courier = next((c for c in couriers if c.get("full_name") == "Demo Courier Ravi"), None)
    if courier is None:
        courier = owner.post(f"{owner.org}/couriers", {"full_name": "Demo Courier Ravi", "phone": "+91 90000 00001",
                                                       "availability": "available", "user_id": courier_user_id})
        step("created courier 'Demo Courier Ravi' (linked to the courier login)")
    courier2 = next((c for c in couriers if c.get("full_name") == "Demo Courier Meena"), None)
    if courier2 is None:
        courier2 = owner.post(f"{owner.org}/couriers", {"full_name": "Demo Courier Meena", "phone": "+91 90000 00002",
                                                        "availability": "available"})
        step("created courier 'Demo Courier Meena'")
    vehicles = {v["registration_number"]: v for v in items(owner.get(f"{owner.org}/vehicles?limit=100"))}
    for reg in ("DL01 DEMO 1", "DL01 DEMO 2"):
        if reg not in vehicles:
            vehicles[reg] = owner.post(f"{owner.org}/vehicles", {"registration_number": reg, "vehicle_type": "van",
                                                                 "capacity_value": "500", "capacity_unit": "kg"})
            step(f"created vehicle {reg}")
    depot = next((d for d in items(owner.get(f"{owner.org}/depots")) if d.get("name") == "Demo Central Hub"), None)
    if depot is None:
        depot = owner.post(f"{owner.org}/depots", {"name": "Demo Central Hub", "line1": "1 Demo Hub Road",
                                                   "city": "New Delhi", "country_code": "IN",
                                                   "latitude": f"{HUB['lat']:.6f}", "longitude": f"{HUB['lon']:.6f}"})
        step("created depot 'Demo Central Hub'")

    print("4. Shipments and parcels")
    def find(ref):
        return next((x for x in items(owner.get(f"{owner.org}/shipments?q={ref}&limit=20")) if x.get("reference") == ref), None)
    ships = {}
    for ref in STOPS:
        ships[ref] = find(ref)
        if ships[ref] is None:
            ships[ref] = owner.post(f"{owner.org}/shipments", shipment_body(ref, cid))
            step(f"created shipment {ref} ({ships[ref]['tracking_number']})")
    s5 = owner.get(f"{owner.org}/shipments/{ships['DEMO-005']['id']}")
    if len(s5.get("parcels", [])) < 2:                       # parcel management: add a second parcel
        owner.post(f"{owner.org}/shipments/{s5['id']}/parcels", {
            "package_type": "envelope", "weight_kg": "0.4", "length_cm": "32", "width_cm": "24", "height_cm": "2",
            "fragile": False, "description": "Synthetic documents"}, expect=(200, 201))
        step("added a second parcel to DEMO-005")
    req_body = shipment_body("DEMO-005", cid, submit=False)
    req_body.pop("customer_id"), req_body.pop("submit")
    req_body["reference"] = "DEMO-PORTAL-1"
    portal_user.post(f"{portal}/shipments", req_body, headers={"Idempotency-Key": "demo-seed-portal-request-1"})

    print("5. Dispatch, route optimisation and delivery (courier app)")
    def status(ref):
        return owner.get(f"{owner.org}/shipments/{ships[ref]['id']}")["status"]

    def unplanned(*refs):           # still 'created' AND on no active dispatch (re-runs never duplicate)
        details = [owner.get(f"{owner.org}/shipments/{ships[r]['id']}") for r in refs]
        return all(d["status"] == "created" and not d.get("dispatch") for d in details)
    if unplanned("DEMO-001", "DEMO-002"):
        d1 = owner.post(f"{owner.org}/dispatches", {"courier_id": courier["id"], "vehicle_id": vehicles["DL01 DEMO 1"]["id"],
                                                    "planned_departure_at": iso(datetime.now(timezone.utc) + timedelta(minutes=2))})
        plan = owner.post(f"{owner.org}/route-plans", {"dispatch_ids": [d1["id"]], "depot_id": depot["id"],
                                                        "shipment_ids": [ships["DEMO-001"]["id"], ships["DEMO-002"]["id"]]})
        owner.post(f"{owner.org}/route-plans/{plan['id']}/accept")
        owner.post(f"{owner.org}/dispatches/{d1['id']}/transitions", {"status": "assigned"})
        metres = (plan.get("metrics") or {}).get("total_distance_m")
        step(f"route plan ({plan.get('method_used', 'heuristic')}) accepted: {plan['assigned_count']} shipments"
             + (f", {metres / 1000:.1f} km estimated" if metres else ""))
        c = sessions["courier"]
        base_path = f"{c.org}/courier/dispatches/{d1['id']}"
        n = [0]

        def act(**b):
            n[0] += 1
            return c.post(f"{base_path}/actions", b, headers={"Idempotency-Key": f"demo-seed-{d1['id']}-{n[0]}"})
        act(action="start_run")
        for stop in c.get(base_path)["stops"]:
            act(action="arrive", stop_id=stop["id"])
            if stop["stop_type"] == "pickup":
                act(action="pickup", stop_id=stop["id"])
            else:
                act(action="deliver", stop_id=stop["id"], proof={"recipient_name": "Demo Recipient", "confirmed": True})
        act(action="return_to_depot")
        step("courier completed the run: DEMO-001 and DEMO-002 delivered with proof of delivery")
    else:
        step(f"delivery run already done (DEMO-001: {status('DEMO-001')}, DEMO-002: {status('DEMO-002')})")
    if not unplanned("DEMO-003", "DEMO-004"):
        step("tomorrow's run for DEMO-003 and DEMO-004 is already planned")
    else:
        tomorrow = datetime.now(timezone.utc).replace(hour=3, minute=0, second=0, microsecond=0) + timedelta(days=1)
        d2 = owner.post(f"{owner.org}/dispatches", {"courier_id": courier2["id"], "vehicle_id": vehicles["DL01 DEMO 2"]["id"],
                                                    "planned_departure_at": iso(tomorrow)})
        plan2 = owner.post(f"{owner.org}/route-plans", {"dispatch_ids": [d2["id"]], "depot_id": depot["id"],
                                                         "shipment_ids": [ships["DEMO-003"]["id"], ships["DEMO-004"]["id"]]})
        owner.post(f"{owner.org}/route-plans/{plan2['id']}/accept")
        step("tomorrow's run planned for DEMO-003 and DEMO-004 (accepted, not started)")
    report["shipments"] = {ref: {"tracking_number": ships[ref]["tracking_number"], "status": status(ref)} for ref in STOPS}

    print("6. Customer tracking and portal")
    tn = ships["DEMO-001"]["tracking_number"]
    public = Session(base, "anonymous").get(f"/api/v1/public/tracking/{tn}")
    step(f"public tracking {tn}: {public.get('status')} (no login; no recipient or courier names)")
    portal_user.get(f"{portal}/dashboard")
    step(f"portal dashboard: {len(items(portal_user.get(f'{portal}/shipments?limit=50')))} shipments visible to the customer")

    print("7. Finance: invoice and manual payment")
    invoices = items(owner.get(f"{owner.org}/invoices?customer_id={cid}&limit=20"))
    inv = next((i for i in invoices if i.get("status") in {"issued", "partially_paid", "paid"}), None)
    if inv is None:
        uninvoiced = owner.get(f"{owner.org}/billing/uninvoiced?customer_id={cid}")
        if items(uninvoiced) or uninvoiced.get("total", 1):
            draft = owner.post(f"{owner.org}/invoices", {"customer_id": cid})
            inv = owner.post(f"{owner.org}/invoices/{draft['id']}/issue")
            step(f"issued invoice {inv['number']} for {inv['total_minor'] / 100:.2f} {inv['currency']}")
    if inv is not None:
        part = max(100, inv["total_minor"] // 2)
        owner.post(f"{owner.org}/payments", {"customer_id": cid, "method": "bank_transfer", "reference": "DEMO-NEFT-1",
                                             "currency": "INR", "received_on": date.today().isoformat(),
                                             "amount_minor": part,
                                             "allocations": [{"invoice_id": inv["id"], "amount_minor": part}]},
                   headers={"Idempotency-Key": f"demo-seed-payment-{inv['id']}"})
        inv = owner.get(f"{owner.org}/invoices/{inv['id']}")
        step(f"invoice {inv['number']}: status {inv['status']}, balance {inv['balance_minor'] / 100:.2f} "
             f"(manual payment recorded; no payment provider)")
        report["invoice"] = {"number": inv["number"], "status": inv["status"]}
    outstanding = (portal_user.get(f"{portal}/dashboard").get("billing") or {}).get("outstanding_minor")
    if outstanding is not None:
        step(f"customer portal shows outstanding balance {outstanding / 100:.2f} INR")

    print("8. Analytics")
    ops = owner.get(f"{owner.org}/analytics/operations?period=today")["kpis"]
    step(f"delivered today: {ops['delivered_shipments']['current']}, "
         f"delivery success rate: {ops['delivery_success_rate']['current']}")
    live = owner.get(f"{owner.org}/operations/live")["counters"]
    step(f"live board: {live}")

    print("9. Role permissions (expected refusals)")
    viewer, courier_s = sessions["viewer"], sessions["courier"]
    probes = {
        "viewer creates a shipment": viewer.call("POST", f"{viewer.org}/shipments", shipment_body("DEMO-001", cid), expect=None)[0],
        "courier opens invoices": courier_s.call("GET", f"{courier_s.org}/invoices", expect=None)[0],
        "customer opens staff shipments": portal_user.call("GET", f"{owner.org}/shipments", expect=None)[0],
        "anonymous opens planner state": Session(base, "anonymous").call("GET", "/api/v1/state", expect=None)[0],
    }
    for name, code in probes.items():
        step(f"{name}: HTTP {code}")
        if code not in (401, 403, 404):
            raise DemoError(f"RBAC probe '{name}' was not refused (HTTP {code})")
    report["rbac_probes"] = probes

    print("10. Background jobs (worker + development outbox)")
    deadline = time.monotonic() + 45
    notified = []
    while outbox is not None and outbox.is_dir() and time.monotonic() < deadline:
        notified = [p for p in outbox.glob("*.eml")
                    if tn in (message_from_bytes(p.read_bytes(), policy=policy.default)["Subject"] or "")]
        if notified:
            break
        time.sleep(2)
    step(f"status-notification emails for {tn} captured by the worker: {len(notified)}"
         + ("" if notified else " (is the worker running? scripts/local-status.ps1)"))
    report["notification_emails"] = len(notified)

    print("11. Platform administration")
    platform = ensure_account(base, "platform", password)
    platform.me = platform.get("/api/v1/auth/me")
    if platform.me["user"].get("is_platform_admin"):
        platform.get("/api/v1/platform/overview")
        orgs = items(platform.get("/api/v1/platform/organizations?limit=200"))
        step(f"platform overview OK ({len(orgs)} organizations visible to the operator)")
        report["platform_admin"] = True
    else:
        code = platform.call("GET", "/api/v1/platform/overview", expect=None)[0]
        step(f"{email('platform')} is not a platform admin yet (HTTP {code}); "
             + ("grant failed" if platform_granted else "local-demo.ps1 grants it with scripts/platform_admin.py"))
        report["platform_admin"] = False
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=os.getenv("COURIER_PUBLIC_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--report", type=Path, help="write a JSON summary (no secrets) to this file")
    args = parser.parse_args()
    host = urllib.parse.urlparse(args.base_url).hostname
    if host not in {"127.0.0.1", "localhost", "::1"}:
        print("Refusing: the demo seed only targets a local (loopback) server.", file=sys.stderr)
        return 2
    password = os.getenv("COURIER_DEMO_PASSWORD") or DEFAULT_PASSWORD
    outbox = Path(os.environ["COURIER_DEV_OUTBOX_DIR"]) if os.getenv("COURIER_DEV_OUTBOX_DIR") else None
    probe = Session(args.base_url, "server")
    try:
        status, _ = probe.call("GET", "/api/v1/health/ready", expect=None)
    except OSError:
        status = 0
    if status != 200:
        print(f"The local server at {args.base_url} is not ready (HTTP {status}). Start it with scripts/local-up.ps1.",
              file=sys.stderr)
        return 2
    print(f"Seeding synthetic demo data into {args.base_url} (idempotent; existing data is never changed)")
    try:
        report = seed(args.base_url, password, outbox, os.getenv("COURIER_DEMO_PLATFORM_GRANT") == "1")
    except DemoError as exc:
        print(f"Demo seed stopped: {exc}", file=sys.stderr)
        return 1
    if args.report:
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\nDemo ready. Accounts (password: see LOCAL_DEMONSTRATION_GUIDE.md or COURIER_DEMO_PASSWORD):")
    for key, addr in report["accounts"].items():
        print(f"  {key:<10} {addr}")
    for ref, s in report["shipments"].items():
        print(f"  {ref}  {s['tracking_number']}  {s['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
