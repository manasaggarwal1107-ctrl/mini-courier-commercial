"""Test client helpers for the authenticated, tenant-scoped commercial API."""
from __future__ import annotations

import uuid
from typing import Any
import re

from starlette.testclient import TestClient

ADDRESS = {"contact_name": "Asha Rao", "phone": "+91 98100 00000", "line1": "12 MG Road", "city": "Gurugram",
           "region": "Haryana", "postal_code": "122001", "country_code": "IN"}


def invitation_token(app, response) -> str:
    """One-time invitation token: from the captured email when mail is configured (the
    response then carries no token), or from ``accept_path`` when the server has no mailer."""
    data = response.json()
    if "accept_path" in data:
        return data["accept_path"].split("token=")[1]
    outbox = app.state.services.mailer.outbox
    email = data["invitation"]["email"]
    body = next(m.body for m in reversed(outbox) if m.to == email)
    return re.search(r"token=([A-Za-z0-9_\-]+)", body).group(1)


def shipment_payload(**overrides: Any) -> dict[str, Any]:
    body = {"reference": f"REF-{uuid.uuid4().hex[:6]}", "sender": dict(ADDRESS),
            "recipient": {**ADDRESS, "contact_name": "Vikram Shah", "line1": "4 Park Street", "city": "Delhi",
                          "postal_code": "110001"},
            "service_type": "express", "priority": "high",
            "parcels": [{"package_type": "box", "weight_kg": "2.5", "length_cm": "30", "width_cm": "20",
                         "height_cm": "10", "fragile": True, "description": "Books"}],
            "submit": True}
    body.update(overrides)
    return body


class ApiUser:
    """One browser-like session: its own cookie jar, CSRF header and selected organization."""

    def __init__(self, app, *, origin: str | None = None) -> None:
        self.client = TestClient(app)
        self.origin = origin
        self.email: str | None = None
        self.password: str | None = None
        self.me: dict[str, Any] = {}
        self.org_id: str | None = None

    # ------------------------------------------------------------ http
    def _headers(self, method: str, extra: dict | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            token = self.client.cookies.get("mc_csrf")
            if token and "x-csrf-token" not in {k.lower() for k in headers}:
                headers["X-CSRF-Token"] = token
            if self.origin:
                headers["Origin"] = self.origin
        if self.org_id and "x-organization-id" not in {k.lower() for k in headers}:
            headers["X-Organization-Id"] = self.org_id
        return headers

    def request(self, method: str, path: str, json: Any = None, headers: dict | None = None, **kw):
        return self.client.request(method, path, json=json, headers=self._headers(method, headers), **kw)

    def get(self, path, **kw): return self.request("GET", path, **kw)
    def post(self, path, json=None, **kw): return self.request("POST", path, json=json if json is not None else {}, **kw)
    def put(self, path, json=None, **kw): return self.request("PUT", path, json=json, **kw)
    def patch(self, path, json=None, **kw): return self.request("PATCH", path, json=json, **kw)
    def delete(self, path, json=None, **kw): return self.request("DELETE", path, json=json, **kw)

    # ------------------------------------------------------------ flows
    def register(self, *, email: str, password: str, organization_name: str | None = None,
                 full_name: str = "Test User"):
        body = {"email": email, "full_name": full_name, "password": password}
        if organization_name:
            body["organization_name"] = organization_name
        r = self.post("/api/v1/auth/register", body)
        assert r.status_code == 201, r.text
        self.email, self.password, self.me = email, password, r.json()
        if self.me["memberships"]:
            self.org_id = self.me["memberships"][0]["organization"]["id"]
        return r

    def login(self, email: str | None = None, password: str | None = None):
        r = self.post("/api/v1/auth/login", {"email": email or self.email, "password": password or self.password})
        if r.status_code == 200:
            self.me = r.json()
        return r

    def refresh_me(self) -> dict[str, Any]:
        r = self.get("/api/v1/auth/me")
        assert r.status_code == 200, r.text
        self.me = r.json()
        return self.me

    @property
    def org(self) -> str:
        assert self.org_id
        return f"/api/v1/organizations/{self.org_id}"

    def invite_and_join(self, other: "ApiUser", role: str) -> str:
        """Invite ``other`` (already registered) into this user's org with ``role``; return membership id."""
        r = self.post(f"{self.org}/invitations", {"email": other.email, "role": role})
        assert r.status_code == 201, r.text
        token = invitation_token(self.client.app, r)
        accepted = other.post("/api/v1/invitations/accept", {"token": token})
        assert accepted.status_code == 200, accepted.text
        other.org_id = self.org_id
        return accepted.json()["membership"]["membership_id"]

    def create_shipment(self, **overrides) -> dict[str, Any]:
        r = self.post(f"{self.org}/shipments", shipment_payload(**overrides))
        assert r.status_code == 201, r.text
        return r.json()

    def create_courier(self, **overrides) -> dict[str, Any]:
        body = {"full_name": f"Courier {uuid.uuid4().hex[:4]}", "phone": "+91 99999 11111", "availability": "available"}
        body.update(overrides)
        r = self.post(f"{self.org}/couriers", body)
        assert r.status_code == 201, r.text
        return r.json()

    def create_vehicle(self, **overrides) -> dict[str, Any]:
        body = {"registration_number": f"HR26 {uuid.uuid4().hex[:4].upper()}", "vehicle_type": "van",
                "capacity_value": "500", "capacity_unit": "kg"}
        body.update(overrides)
        r = self.post(f"{self.org}/vehicles", body)
        assert r.status_code == 201, r.text
        return r.json()


# ---------------------------------------------------------------- Wave 2 helpers
DEPOT = {"name": "Central hub", "line1": "1 Hub Road", "city": "New Delhi", "country_code": "IN",
         "latitude": "28.613900", "longitude": "77.209000"}


def located(lat: float, lon: float, **extra: Any) -> dict[str, Any]:
    return {**ADDRESS, "latitude": f"{lat:.6f}", "longitude": f"{lon:.6f}", **extra}


def located_shipment(lat: float, lon: float, **overrides: Any) -> dict[str, Any]:
    """A submitted shipment whose sender is at the depot and whose recipient has coordinates."""
    body = shipment_payload(sender=located(28.6139, 77.2090, contact_name="Hub Sender"),
                            recipient=located(lat, lon, contact_name="Recipient", city="Delhi"))
    body.update(overrides)
    return body


def setup_dispatch(user: "ApiUser", *, capacity: str = "500", planned: str = "2030-01-01T08:00:00Z") -> dict[str, Any]:
    """A planned dispatch with an available courier and an active vehicle."""
    courier = user.create_courier()
    vehicle = user.create_vehicle(capacity_value=capacity)
    r = user.post(f"{user.org}/dispatches", {"courier_id": courier["id"], "vehicle_id": vehicle["id"],
                                             "planned_departure_at": planned})
    assert r.status_code == 201, r.text
    return {**r.json(), "courier_rec": courier, "vehicle_rec": vehicle}


def create_depot(user: "ApiUser", **overrides: Any) -> dict[str, Any]:
    r = user.post(f"{user.org}/depots", {**DEPOT, "name": f"Hub {uuid.uuid4().hex[:5]}", **overrides})
    assert r.status_code == 201, r.text
    return r.json()


def setup_billing(user: "ApiUser", *, currency: str = "INR") -> dict[str, Any]:
    """GST 18% (CGST 9 + SGST 9), an express rate card and an active customer."""
    tax = user.post(f"{user.org}/tax-rates", {"code": f"GST18-{uuid.uuid4().hex[:4]}", "name": "GST 18%",
                                              "components": [{"name": "CGST", "rate_bps": 900},
                                                             {"name": "SGST", "rate_bps": 900}]})
    assert tax.status_code == 201, tax.text
    card = user.post(f"{user.org}/rate-cards", {
        "name": "Express standard", "service_type": "express", "currency": currency, "base_fee_minor": 5000,
        "included_weight_g": 500, "weight_step_g": 500, "per_step_minor": 2000, "fragile_surcharge_minor": 1500,
        "tax_rate_id": tax.json()["id"]})
    assert card.status_code == 201, card.text
    customer = user.post(f"{user.org}/customers", {"name": f"Acme {uuid.uuid4().hex[:4]}", "currency": currency,
                                                   "email": "billing@acme.example", "payment_terms_days": 15,
                                                   "billing_line1": "1 Acme Way", "billing_city": "Delhi",
                                                   "billing_country_code": "IN", "tax_id": "07AAAAA0000A1Z5"})
    assert customer.status_code == 201, customer.text
    return {"tax": tax.json(), "card": card.json(), "customer": customer.json()}


EXPRESS_SUBTOTAL = 14_500   # 50.00 base + 4 x 20.00 weight steps + 15.00 fragile (2.5 kg fragile parcel)
EXPRESS_TAX = 2_610         # CGST 13.05 + SGST 13.05
EXPRESS_TOTAL = EXPRESS_SUBTOTAL + EXPRESS_TAX


def portal_user(owner: "ApiUser", make_user, customer_id: str, role: str = "customer_user") -> "ApiUser":
    person = make_user(None)
    r = owner.post(f"{owner.org}/customers/{customer_id}/invitations", {"email": person.email, "role": role})
    assert r.status_code == 201, r.text
    token = invitation_token(owner.client.app, r)
    accepted = person.post("/api/v1/portal/invitations/accept", {"token": token})
    assert accepted.status_code == 200, accepted.text
    person.portal = f"/api/v1/portal/{owner.org_id}"
    return person
