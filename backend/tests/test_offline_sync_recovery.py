"""Remediation D (server side): one logical courier action is applied at most once across
/actions and /sync, across retries with new transport timestamps, and across session expiry."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.api.framework import iso
from test_delivery_operations import Run, _key


def _timeline(run):
    return [e["event_type"] for e in run.owner.get(f"{run.owner.org}/dispatches/{run.dispatch['id']}/timeline").json()["items"]]


def _sync(run, actions, user=None):
    return (user or run.courier_user).post(f"{run.base}/sync", {"actions": actions})


def test_request_applied_but_response_lost_then_synced_with_same_key_is_a_duplicate(make_user):
    run = Run(make_user)
    occurred = iso(datetime.now(timezone.utc) - timedelta(seconds=30))
    key = _key()
    # Attempt 1 reaches the server and is applied, but the courier's phone never sees the response.
    first = run.courier_user.post(f"{run.base}/actions", {"action": "start_run", "occurred_at": occurred,
                                                          "device_sent_at": occurred},
                                  headers={"Idempotency-Key": key})
    assert first.status_code == 200
    # The phone queued the SAME operation (same key and device time) and later uploads it via /sync
    # with a NEW device_sent_at. It must be recognised, not applied twice and not rejected.
    later = iso(datetime.now(timezone.utc))
    res = _sync(run, [{"action": "start_run", "idempotency_key": key, "occurred_at": occurred, "device_sent_at": later}]).json()
    assert res["results"][0]["result"] == "duplicate", res
    assert _timeline(run).count("run_started") == 1


def test_repeated_sync_attempts_with_new_transport_timestamps_apply_once(make_user):
    run = Run(make_user)
    run.act("start_run")
    [pickup] = run.stops(run.shipments[0], "pickup")
    key, occurred = _key(), iso(datetime.now(timezone.utc) - timedelta(seconds=10))
    item = {"action": "pickup", "stop_id": pickup["id"], "idempotency_key": key, "occurred_at": occurred,
            "latitude": "28.700100", "longitude": "77.100100"}
    one = _sync(run, [{**item, "device_sent_at": iso(datetime.now(timezone.utc))}]).json()
    two = _sync(run, [{**item, "device_sent_at": iso(datetime.now(timezone.utc) + timedelta(seconds=5))}]).json()
    three = _sync(run, [{**item, "device_sent_at": iso(datetime.now(timezone.utc) + timedelta(seconds=9))}]).json()
    assert [one["results"][0]["result"], two["results"][0]["result"], three["results"][0]["result"]] == \
        ["applied", "duplicate", "duplicate"]
    assert _timeline(run).count("pickup_completed") == 1


def test_same_key_for_a_different_action_is_still_refused(make_user):
    run = Run(make_user)
    run.act("start_run")
    [pickup] = run.stops(run.shipments[0], "pickup")
    key = _key()
    assert _sync(run, [{"action": "arrive", "stop_id": pickup["id"], "idempotency_key": key}]).json()["results"][0]["result"] == "applied"
    other = _sync(run, [{"action": "pickup", "stop_id": pickup["id"], "idempotency_key": key}]).json()["results"][0]
    assert other["result"] == "rejected" and other["error"]["code"] == "idempotency_key_reused"


def test_expired_session_rejects_sync_without_applying_and_retry_after_sign_in_applies_once(make_user):
    run = Run(make_user)
    run.act("start_run")
    [pickup] = run.stops(run.shipments[0], "pickup")
    item = {"action": "pickup", "stop_id": pickup["id"], "idempotency_key": _key(),
            "occurred_at": iso(datetime.now(timezone.utc) - timedelta(minutes=1))}
    assert run.courier_user.post("/api/v1/auth/logout-all", {}).status_code == 200      # session revoked
    denied = _sync(run, [item])
    assert denied.status_code == 401
    assert _timeline(run).count("pickup_completed") == 0
    run.courier_user.login()                                                            # signs in again
    assert _sync(run, [item]).json()["results"][0]["result"] == "applied"
    assert _sync(run, [item]).json()["results"][0]["result"] == "duplicate"
    assert _timeline(run).count("pickup_completed") == 1


def test_another_courier_cannot_replay_or_read_someone_elses_queued_action(make_user):
    run = Run(make_user)
    run.act("start_run")
    [pickup] = run.stops(run.shipments[0], "pickup")
    item = {"action": "pickup", "stop_id": pickup["id"], "idempotency_key": _key()}
    other = make_user(None)
    run.owner.invite_and_join(other, "courier")
    run.owner.create_courier(user_id=other.me["user"]["id"])
    assert other.post(run.base.replace(run.courier_user.org, other.org) + "/sync", {"actions": [item]}).status_code == 404
    assert _timeline(run).count("pickup_completed") == 0
