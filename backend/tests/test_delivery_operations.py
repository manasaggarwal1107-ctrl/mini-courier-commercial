"""Phase 07: courier operations, idempotent ordered events, proof of delivery, public tracking, live board."""
import base64
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from api_support import ApiUser, create_depot, located_shipment

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _key() -> str:
    return f"k-{uuid.uuid4().hex}"


class Run:
    """An accepted, assigned dispatch whose courier has a linked login."""

    def __init__(self, make_user, coords=((28.70, 77.10), (28.52, 77.30))):
        self.owner = make_user("Ops Org")
        self.courier_user = make_user(None)
        self.owner.invite_and_join(self.courier_user, "courier")
        owner = self.owner
        self.courier = owner.create_courier(user_id=self.courier_user.me["user"]["id"], availability="available")
        vehicle = owner.create_vehicle()
        self.dispatch = owner.post(f"{owner.org}/dispatches", {
            "courier_id": self.courier["id"], "vehicle_id": vehicle["id"],
            "planned_departure_at": iso(datetime.now(timezone.utc) + timedelta(minutes=5))}).json()
        depot = create_depot(owner)
        self.shipments = [owner.post(f"{owner.org}/shipments", located_shipment(lat, lon)).json() for lat, lon in coords]
        plan = owner.post(f"{owner.org}/route-plans", {"dispatch_ids": [self.dispatch["id"]], "depot_id": depot["id"],
                                                        "shipment_ids": [s["id"] for s in self.shipments]}).json()
        assert owner.post(f"{owner.org}/route-plans/{plan['id']}/accept").status_code == 200
        assert owner.post(f"{owner.org}/dispatches/{self.dispatch['id']}/transitions",
                          {"status": "assigned"}).status_code == 200
        self.base = f"{self.courier_user.org}/courier/dispatches/{self.dispatch['id']}"

    def act(self, action, key=None, user=None, **body):
        user = user or self.courier_user
        return user.post(f"{self.base}/actions", {"action": action, **body},
                         headers={"Idempotency-Key": key or _key()})

    def view(self):
        return self.courier_user.get(self.base).json()

    def stops(self, shipment, kind=None):
        return [s for s in self.view()["stops"] if s["shipment"]["id"] == shipment["id"]
                and (kind is None or s["stop_type"] == kind)]

    def complete_pickup(self, shipment):
        [stop] = self.stops(shipment, "pickup")
        assert self.act("pickup", stop_id=stop["id"]).status_code == 200
        return stop

    def deliver(self, shipment, **proof):
        [stop] = self.stops(shipment, "delivery")
        return self.act("deliver", stop_id=stop["id"], proof={"recipient_name": "R. Kumar", "confirmed": True, **proof})


@pytest.fixture
def run(make_user):
    return Run(make_user)


def test_courier_sees_only_own_assigned_dispatches(make_user, run):
    mine = run.courier_user.get(f"{run.courier_user.org}/courier/dispatches").json()["items"]
    assert [d["id"] for d in mine] == [run.dispatch["id"]] and mine[0]["has_route"]
    view = run.view()
    stop = view["stops"][0]
    assert set(stop["contact"]) == {"name", "phone", "company"}  # no email, no declared value, no billing
    assert "declared_value_minor" not in str(view) and "email" not in str(view)
    # A second courier in the same org cannot see this dispatch.
    other = make_user(None)
    run.owner.invite_and_join(other, "courier")
    run.owner.create_courier(user_id=other.me["user"]["id"])
    assert other.get(f"{other.org}/courier/dispatches").json()["items"] == []
    assert other.get(run.base.replace(run.courier_user.org, other.org)).status_code == 404
    assert run.act("start_run", user=other).status_code == 404
    # Organization-wide endpoints stay closed to couriers.
    for path in ("/shipments", f"/shipments/{run.shipments[0]['id']}", "/dispatches", "/operations/live"):
        assert run.courier_user.get(f"{run.courier_user.org}{path}").status_code == 403


def test_full_delivery_flow_with_proof_and_public_tracking(run):
    assert run.act("start_run").status_code == 200
    assert run.view()["status"] == "in_progress"
    s = run.shipments[0]
    [pickup] = run.stops(s, "pickup")
    assert run.act("arrive", stop_id=pickup["id"]).status_code == 200
    run.complete_pickup(s)
    photo = run.courier_user.post(f"{run.courier_user.org}/courier/proof-files",
                                  {"purpose": "photo", "content_type": "image/png", "data_base64": PNG})
    assert photo.status_code == 201 and photo.json()["development_storage"] is True
    r = run.deliver(s, photo_object_id=photo.json()["object_id"], recipient_relationship="Self")
    assert r.status_code == 200, r.text
    assert r.json()["shipment_status"] == "delivered"
    owner = run.owner
    detail = owner.get(f"{owner.org}/shipments/{s['id']}").json()
    assert detail["status"] == "delivered" and detail["delivered_at"]
    events = owner.get(f"{owner.org}/shipments/{s['id']}/events").json()["items"]
    assert [e["status_to"] for e in events if e["status_to"]][:3] == ["delivered", "out_for_delivery", "picked_up"]
    assert all(e["source"] == "courier" for e in events if e["status_to"] in ("picked_up", "delivered"))
    proof = owner.get(f"{owner.org}/shipments/{s['id']}/proof").json()
    assert proof["recipient_name"] == "R. Kumar" and proof["photo_object_id"] == photo.json()["object_id"]
    img = owner.get(f"{owner.org}/shipments/{s['id']}/proof/files/{proof['photo_object_id']}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    timeline = owner.get(f"{owner.org}/dispatches/{run.dispatch['id']}/timeline").json()["items"]
    assert [e["event_type"] for e in timeline][:4] == ["run_started", "stop_arrived", "pickup_completed",
                                                      "delivery_completed"]
    public = ApiUser(owner.client.app).get(f"/api/v1/public/tracking/{s['tracking_number']}")
    assert public.status_code == 200 and public.json()["status"] == "delivered"


def test_public_tracking_exposes_no_personal_data(run):
    run.act("start_run")
    s = run.shipments[0]
    run.complete_pickup(s)
    run.deliver(s)
    anon = ApiUser(run.owner.client.app)
    r = anon.get(f"/api/v1/public/tracking/{s['tracking_number'].lower()}")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store" and "noindex" in r.headers["x-robots-tag"]
    body = r.json()
    assert set(body) == {"tracking_number", "carrier", "status", "status_label", "service_type", "origin",
                         "destination", "expected_delivery_date", "delivered_at", "events"}
    assert set(body["destination"]) == {"city", "country_code"}
    text = r.text
    for secret in ("Recipient", "Hub Sender", "R. Kumar", "98100", "MG Road", "Park Street", "28.7", "77.1",
                   run.courier["full_name"], "@", "instructions", "declared"):
        assert secret not in text, secret
    assert {e["label"] for e in body["events"]} >= {"Picked up", "Delivered"}


def test_public_tracking_is_non_enumerable_and_rate_limited(run):
    anon = ApiUser(run.owner.client.app)
    real = run.shipments[0]["tracking_number"]
    fake = real[:-1] + ("0" if real[-1] != "0" else "1")       # wrong check character
    unknown = anon.get("/api/v1/public/tracking/MC00000000000" + "0")
    assert anon.get(f"/api/v1/public/tracking/{fake}").json() == unknown.json() or unknown.status_code == 404
    assert anon.get("/api/v1/public/tracking/not-a-number").status_code == 404
    draft = run.owner.create_shipment(submit=False)
    assert anon.get(f"/api/v1/public/tracking/{draft['tracking_number']}").status_code == 404
    codes = [anon.get(f"/api/v1/public/tracking/{real}").status_code for _ in range(35)]
    assert 429 in codes and codes.index(429) >= 25


def test_idempotent_actions_replay_without_duplicating(run):
    key = _key()
    first = run.act("start_run", key=key)
    again = run.act("start_run", key=key)
    assert first.status_code == again.status_code == 200
    assert again.headers.get("idempotent-replayed") == "true" and again.json() == first.json()
    timeline = run.owner.get(f"{run.owner.org}/dispatches/{run.dispatch['id']}/timeline").json()["items"]
    assert [e["event_type"] for e in timeline].count("run_started") == 1
    # Reusing a key for a different request is refused; a missing key is refused.
    reused = run.act("report_exception", key=key, exception_type="delay", notes="Traffic")
    assert reused.status_code == 422 and reused.json()["error"]["code"] == "idempotency_key_reused"
    missing = run.courier_user.post(f"{run.base}/actions", {"action": "report_exception", "exception_type": "delay",
                                                            "notes": "x"})
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "idempotency_key_required"
    # A different key for an action that already happened is a state conflict, not a duplicate.
    assert run.act("start_run").status_code == 409


def test_out_of_order_sync_is_replayed_in_event_order(run):
    run.act("start_run")
    s = run.shipments[0]
    [pickup] = run.stops(s, "pickup")
    [delivery] = run.stops(s, "delivery")
    t0 = datetime.now(timezone.utc) - timedelta(minutes=30)
    actions = [  # uploaded newest-first, as a phone flushing its queue might
        {"action": "deliver", "stop_id": delivery["id"], "occurred_at": iso(t0 + timedelta(minutes=20)),
         "idempotency_key": _key(), "proof": {"recipient_name": "Neighbour", "confirmed": True}},
        {"action": "arrive", "stop_id": delivery["id"], "occurred_at": iso(t0 + timedelta(minutes=15)),
         "idempotency_key": _key()},
        {"action": "pickup", "stop_id": pickup["id"], "occurred_at": iso(t0 + timedelta(minutes=5)),
         "idempotency_key": _key()},
        {"action": "arrive", "stop_id": pickup["id"], "occurred_at": iso(t0), "idempotency_key": _key()},
    ]
    r = run.courier_user.post(f"{run.base}/sync", {"actions": actions})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] == 4 and body["rejected"] == 0
    assert [x["index"] for x in body["results"]] == [0, 1, 2, 3]
    again = run.courier_user.post(f"{run.base}/sync", {"actions": actions}).json()
    assert again["duplicates"] == 4 and again["applied"] == 0
    events = run.owner.get(f"{run.owner.org}/shipments/{s['id']}/events").json()["items"]
    delivered = [e for e in events if e["status_to"] == "delivered"]
    assert len(delivered) == 1 and delivered[0]["occurred_at"].startswith(iso(t0 + timedelta(minutes=20))[:16])
    assert delivered[0]["recorded_at"] > delivered[0]["occurred_at"]  # receipt time kept separately


def test_late_arrival_backfills_and_invalid_items_are_rejected_individually(run):
    run.act("start_run")
    s = run.shipments[0]
    [pickup] = run.stops(s, "pickup")
    run.complete_pickup(s)
    late = run.act("arrive", stop_id=pickup["id"], occurred_at=iso(datetime.now(timezone.utc) - timedelta(minutes=3)))
    assert late.status_code == 409  # pickup already stamped an arrival time
    [delivery] = run.stops(s, "delivery")
    r = run.courier_user.post(f"{run.base}/sync", {"actions": [
        {"action": "deliver", "stop_id": delivery["id"], "idempotency_key": _key(),
         "proof": {"recipient_name": "A", "confirmed": True}},
        {"action": "pickup", "stop_id": delivery["id"], "idempotency_key": _key()},   # wrong stop type
    ]}).json()
    assert [x["result"] for x in r["results"]] == ["applied", "rejected"]
    assert r["results"][1]["error"]["code"] in {"stop_resolved", "wrong_stop_type"}


def test_clock_skew_is_corrected_and_bad_times_rejected(run):
    now = datetime.now(timezone.utc)
    slow_device = now - timedelta(minutes=10)          # device clock 10 minutes behind
    r = run.act("start_run", occurred_at=iso(slow_device - timedelta(seconds=30)), device_sent_at=iso(slow_device))
    assert r.status_code == 200
    skew = r.json()["clock_skew"]
    assert skew["skew_corrected"] and 590 <= skew["clock_skew_s"] <= 610
    corrected = datetime.fromisoformat(r.json()["occurred_at"].replace("Z", "+00:00"))
    assert abs((corrected - (now - timedelta(seconds=30))).total_seconds()) < 15
    future = run.act("report_exception", exception_type="delay", notes="x", occurred_at=iso(now + timedelta(hours=1)))
    assert future.status_code == 422
    old = run.act("report_exception", exception_type="delay", notes="x", occurred_at=iso(now - timedelta(days=8)))
    assert old.status_code == 422 and old.json()["error"]["code"] == "event_too_old"


def test_failed_attempt_creates_exception_and_return_to_depot_completes_run(run):
    owner = run.owner
    run.act("start_run")
    first, second = run.shipments
    run.complete_pickup(first)
    run.deliver(first)
    run.complete_pickup(second)
    [delivery] = run.stops(second, "delivery")
    early = run.act("return_to_depot")
    assert early.status_code == 409 and early.json()["error"]["code"] == "stops_unresolved"
    failed = run.act("delivery_failed", stop_id=delivery["id"], reason_code="recipient_unavailable", notes="No answer")
    assert failed.status_code == 200 and failed.json()["attempt"] == 1
    board = owner.get(f"{owner.org}/operations/live").json()
    assert board["counters"]["failed_attempts_today"] == 1 and board["counters"]["deliveries_completed_today"] == 1
    assert board["counters"]["open_exceptions"] == 1 and board["counters"]["in_progress_dispatches"] == 1
    assert board["dispatches"][0]["stops_failed"] == 1 and board["dispatches"][0]["courier"]["availability"] == "on_duty"
    [exc] = board["exceptions"]
    assert exc["exception_type"] == "recipient_unavailable" and exc["tracking_number"] == second["tracking_number"]
    done = run.act("return_to_depot")
    assert done.status_code == 200 and done.json()["dispatch"]["status"] == "completed"
    assert owner.get(f"{owner.org}/shipments/{second['id']}").json()["status"] == "at_facility"
    assert owner.get(f"{owner.org}/couriers/{run.courier['id']}").json()["availability"] == "available"
    resolved = owner.post(f"{owner.org}/operations/exceptions/{exc['id']}/resolve", {"note": "Rescheduled"})
    assert resolved.status_code == 200 and resolved.json()["status"] == "resolved"
    assert owner.post(f"{owner.org}/operations/exceptions/{exc['id']}/resolve", {"note": "x"}).status_code == 409
    assert owner.get(f"{owner.org}/operations/live").json()["counters"]["open_exceptions"] == 0


def test_actions_require_valid_state_and_stop_types(run):
    s = run.shipments[0]
    [pickup] = run.stops(s, "pickup")
    assert run.act("pickup", stop_id=pickup["id"]).json()["error"]["code"] == "run_not_started"
    run.act("start_run")
    [delivery] = run.stops(s, "delivery")
    assert run.act("pickup", stop_id=delivery["id"]).json()["error"]["code"] == "wrong_stop_type"
    early = run.deliver(s)
    assert early.status_code == 409 and early.json()["error"]["code"] == "not_out_for_delivery"
    no_proof = run.act("deliver", stop_id=delivery["id"])
    assert no_proof.status_code == 422
    unconfirmed = run.act("deliver", stop_id=delivery["id"], proof={"recipient_name": "A", "confirmed": False})
    assert unconfirmed.status_code == 422
    assert run.act("arrive", stop_id=str(uuid.uuid4())).status_code == 404
    assert run.act("skip_stop", stop_id=delivery["id"], notes="Closed").json()["error"]["code"] == "cannot_skip_delivery"


def test_proof_file_authorization_and_validation(make_user, run):
    up = lambda u, **b: u.post(f"{u.org}/courier/proof-files", {"purpose": "photo",  # noqa: E731
                                                                 "content_type": "image/png", "data_base64": PNG, **b})
    bad = up(run.courier_user, data_base64=base64.b64encode(b"<svg onload=alert(1)>").decode())
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_file"
    mismatch = up(run.courier_user, content_type="image/jpeg")
    assert mismatch.status_code == 422
    owner_upload = run.owner.post(f"{run.owner.org}/courier/proof-files",
                                  {"purpose": "photo", "content_type": "image/png", "data_base64": PNG})
    assert owner_upload.status_code == 403 and owner_upload.json()["error"]["code"] == "not_a_courier"
    # A file uploaded by another courier cannot be attached.
    other = make_user(None)
    run.owner.invite_and_join(other, "courier")
    run.owner.create_courier(user_id=other.me["user"]["id"])
    foreign_file = up(other).json()["object_id"]
    run.act("start_run")
    s = run.shipments[0]
    run.complete_pickup(s)
    r = run.deliver(s, signature_object_id=foreign_file)
    assert r.status_code == 404
    # Purpose must match; a used file cannot be reused.
    mine = up(run.courier_user).json()["object_id"]
    assert run.deliver(s, signature_object_id=mine).status_code == 404
    assert run.deliver(s, photo_object_id=mine).status_code == 200
    s2 = run.shipments[1]
    run.complete_pickup(s2)
    assert run.deliver(s2, photo_object_id=mine).json()["error"]["code"] == "file_already_used"


def test_delivery_operations_are_tenant_isolated(make_user, run):
    run.act("start_run")
    s = run.shipments[0]
    run.complete_pickup(s)
    run.deliver(s)
    intruder = make_user("Intruder Org")
    org = intruder.org
    assert intruder.get(f"{org}/shipments/{s['id']}/proof").status_code == 404
    assert intruder.get(f"{org}/dispatches/{run.dispatch['id']}/timeline").status_code == 404
    assert run.dispatch["id"] not in str(intruder.get(f"{org}/operations/live").json())
    # Using the victim org id in the path is refused at tenant resolution.
    assert intruder.get(f"{run.owner.org}/operations/live").status_code == 404
    assert intruder.get(f"{run.owner.org}/courier/dispatches").status_code == 404


def test_concurrent_duplicate_and_conflicting_courier_actions(run, is_postgres, app):
    if not is_postgres:
        pytest.skip("Concurrency semantics are verified on PostgreSQL (SQLite serialises all writers)")
    run.act("start_run")
    s = run.shipments[0]
    run.complete_pickup(s)
    [delivery] = run.stops(s, "delivery")

    def parallel(keys):
        barrier = threading.Barrier(len(keys))
        out: list[tuple[int, bool]] = []

        def worker(key):
            client = ApiUser(app)
            client.client.cookies = run.courier_user.client.cookies
            client.org_id = run.courier_user.org_id
            barrier.wait()
            r = client.post(f"{run.base}/actions", {"action": "deliver", "stop_id": delivery["id"],
                                                    "proof": {"recipient_name": "Same", "confirmed": True}},
                            headers={"Idempotency-Key": key})
            out.append((r.status_code, r.headers.get("idempotent-replayed") == "true"))

        threads = [threading.Thread(target=worker, args=(k,)) for k in keys]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        return out

    same = parallel([_key()] * 4)
    assert sorted(code for code, _ in same).count(200) >= 1 and all(c in (200, 409) for c, _ in same)
    assert sum(1 for c, replay in same if c == 200 and not replay) == 1
    events = run.owner.get(f"{run.owner.org}/shipments/{s['id']}/events").json()["items"]
    assert [e["status_to"] for e in events].count("delivered") == 1
    # Different keys racing on another stop: exactly one wins.
    s2 = run.shipments[1]
    run.complete_pickup(s2)
    [delivery] = run.stops(s2, "delivery")
    racing = parallel([_key() for _ in range(3)])
    assert sorted(c for c, _ in racing) == [200, 409, 409]


def test_database_rate_limiter_is_shared_between_instances(app):
    from app.core.security import DatabaseRateLimiter
    sessions = app.state.services.sessions
    a, b = DatabaseRateLimiter(sessions), DatabaseRateLimiter(sessions)
    key = f"shared-test:{uuid.uuid4()}"
    results = [(a if i % 2 else b).hit(key, 5, 60) for i in range(7)]
    assert results == [True] * 5 + [False, False]
    a.reset(key)
    assert b.hit(key, 5, 60) is True
