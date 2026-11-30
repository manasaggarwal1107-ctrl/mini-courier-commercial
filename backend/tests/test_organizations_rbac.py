"""Phase 03: organizations, memberships, invitations and role-based access control."""
from __future__ import annotations

import pytest
from api_support import invitation_token

from app.core.permissions import (ROLE_PERMISSIONS, Permission, Role, can_assign_role, can_manage_member,
                                  permissions_for)


# --------------------------------------------------------------- unit: matrix
def test_owner_has_everything_and_admin_lacks_ownership():
    assert ROLE_PERMISSIONS[Role.OWNER] == frozenset(Permission)
    assert Permission.ORGANIZATION_OWNERSHIP not in ROLE_PERMISSIONS[Role.ADMIN]


@pytest.mark.parametrize("role,denied", [
    (Role.DISPATCHER, {Permission.MEMBERS_MANAGE, Permission.ORGANIZATION_MANAGE, Permission.COURIERS_MANAGE,
                       Permission.SHIPMENTS_CANCEL, Permission.BILLING_VIEW}),
    (Role.COURIER, {Permission.COURIERS_MANAGE, Permission.VEHICLES_MANAGE, Permission.SHIPMENTS_CREATE,
                    Permission.DISPATCH_MANAGE, Permission.MEMBERS_VIEW}),
    (Role.FINANCE_MANAGER, {Permission.SHIPMENTS_CREATE, Permission.COURIERS_VIEW, Permission.DISPATCH_MANAGE}),
    (Role.VIEWER, {Permission.SHIPMENTS_CREATE, Permission.SHIPMENTS_UPDATE, Permission.PLANNING_MANAGE}),
])
def test_role_denials(role, denied):
    assert not (permissions_for(role) & denied)


def test_no_role_can_grant_beyond_its_own_permissions():
    for actor in Role:
        for target in Role:
            if can_assign_role(actor, target):
                assert ROLE_PERMISSIONS[target] <= ROLE_PERMISSIONS[actor]
    assert not can_assign_role(Role.ADMIN, Role.OWNER)
    assert can_assign_role(Role.OWNER, Role.OWNER)
    assert not can_manage_member(Role.ADMIN, Role.ADMIN)
    assert not can_manage_member(Role.DISPATCHER, Role.COURIER)
    assert permissions_for("not-a-role") == frozenset()


# ---------------------------------------------------------- org workflows
def test_org_detail_update_and_roles(make_user):
    owner = make_user("Detail Org")
    r = owner.get(owner.org)
    assert r.status_code == 200 and r.json()["membership"]["role"] == "owner"
    upd = owner.patch(owner.org, {"name": "Renamed Logistics", "contact_phone": "+91 11 2345 6789",
                                  "default_currency": "usd"})
    assert upd.status_code == 200, upd.text
    assert upd.json()["organization"]["name"] == "Renamed Logistics"
    assert upd.json()["organization"]["settings"]["default_currency"] == "USD"
    assert owner.patch(owner.org, {"status": "suspended"}).status_code == 422  # not client-assignable
    roles = owner.get(f"{owner.org}/roles").json()
    assert {r["role"] for r in roles["roles"]} == {r.value for r in Role}


def test_user_can_belong_to_multiple_organizations(make_user, app):
    a, b = make_user("Multi A"), make_user("Multi B")
    member = make_user(None)
    a.invite_and_join(member, "dispatcher")
    b.invite_and_join(member, "viewer")
    roles = {m["organization"]["id"]: m["role"] for m in member.refresh_me()["memberships"]}
    assert roles == {a.org_id: "dispatcher", b.org_id: "viewer"}
    # Permissions are per-organization: dispatcher in A can create, viewer in B cannot.
    member.org_id = a.org_id
    assert member.post(f"{member.org}/shipments", {}).status_code == 422  # authorised, invalid body
    member.org_id = b.org_id
    assert member.post(f"{member.org}/shipments", {}).status_code == 403


def test_invitation_rules(make_user, app):
    owner = make_user("Invite Org")
    invitee = make_user(None)
    stranger = make_user(None)
    r = owner.post(f"{owner.org}/invitations", {"email": invitee.email, "role": "operations_manager"})
    assert r.status_code == 201
    assert "accept_path" not in r.json() and r.json()["email_delivery"] == "sent"   # emailed, not returned
    token = invitation_token(app, r)
    listed = owner.get(f"{owner.org}/invitations").json()["items"]
    assert listed[0]["state"] == "pending" and "token" not in str(listed)
    # A different account cannot use someone else's invitation.
    assert stranger.post("/api/v1/invitations/accept", {"token": token}).status_code == 400
    assert invitee.post("/api/v1/invitations/accept", {"token": token}).status_code == 200
    assert invitee.post("/api/v1/invitations/accept", {"token": token}).status_code == 400  # single use
    assert owner.post(f"{owner.org}/invitations", {"email": invitee.email, "role": "viewer"}).status_code == 409


def test_privilege_escalation_is_blocked(make_user):
    owner = make_user("Escalation Org")
    admin, dispatcher = make_user(None), make_user(None)
    admin_mid = owner.invite_and_join(admin, "admin")
    disp_mid = owner.invite_and_join(dispatcher, "dispatcher")
    owner_mid = owner.me["memberships"][0]["membership_id"]
    # Admin cannot create owners, promote anyone to owner, or touch the owner / other admins.
    assert admin.post(f"{admin.org}/invitations", {"email": "x@example.com", "role": "owner"}).status_code == 403
    assert admin.patch(f"{admin.org}/members/{disp_mid}", {"role": "owner"}).status_code == 403
    assert admin.patch(f"{admin.org}/members/{owner_mid}", {"role": "viewer"}).status_code == 403
    assert admin.delete(f"{admin.org}/members/{owner_mid}").status_code == 403
    # Nobody can change their own role.
    assert admin.patch(f"{admin.org}/members/{admin_mid}", {"role": "owner"}).status_code == 403
    # Dispatcher cannot manage members or organization settings (owner/admin-only actions).
    assert dispatcher.get(f"{dispatcher.org}/members").status_code == 403
    assert dispatcher.patch(f"{dispatcher.org}/members/{disp_mid}", {"role": "admin"}).status_code == 403
    assert dispatcher.patch(dispatcher.org, {"name": "Hijacked"}).status_code == 403
    assert dispatcher.post(f"{dispatcher.org}/invitations", {"email": "y@example.com", "role": "viewer"}).status_code == 403
    assert dispatcher.get(f"{dispatcher.org}/audit-events").status_code == 403
    # Admin may manage lower roles.
    assert admin.patch(f"{admin.org}/members/{disp_mid}", {"role": "courier"}).status_code == 200


def test_last_owner_protection(make_user):
    owner = make_user("Last Owner Org")
    own_mid = owner.me["memberships"][0]["membership_id"]
    assert owner.post(f"{owner.org}/leave").status_code == 409
    co_owner = make_user(None)
    co_mid = owner.invite_and_join(co_owner, "owner")
    assert co_owner.patch(f"{co_owner.org}/members/{own_mid}", {"role": "admin"}).status_code == 200
    assert co_owner.post(f"{co_owner.org}/leave").status_code == 409  # now the only owner
    assert co_mid


def test_revoked_membership_loses_access_immediately(make_user):
    owner = make_user("Revoke Org")
    member = make_user(None)
    mid = owner.invite_and_join(member, "operations_manager")
    shipment = owner.create_shipment()
    assert member.get(f"{member.org}/shipments/{shipment['id']}").status_code == 200
    assert owner.delete(f"{owner.org}/members/{mid}").status_code == 200
    for path in (f"{member.org}/shipments/{shipment['id']}", f"{member.org}/shipments", member.org):
        assert member.get(path).status_code == 404
    assert member.get("/api/state").status_code == 404
    assert member.refresh_me()["memberships"] == []
    members = owner.get(f"{owner.org}/members?status=revoked").json()["items"]
    assert any(m["membership_id"] == mid for m in members)


def test_courier_cannot_modify_administrative_resources(make_user):
    owner = make_user("Courier Rights Org")
    courier_user = make_user(None)
    owner.invite_and_join(courier_user, "courier")
    shipment = owner.create_shipment()
    org = courier_user.org
    # Wave 2: couriers have no organization-wide shipment/dispatch visibility; they work only
    # through /courier/* endpoints scoped to their own assigned dispatches.
    denied = [courier_user.get(f"{org}/shipments/{shipment['id']}"),
              courier_user.get(f"{org}/shipments"),
              courier_user.get(f"{org}/dispatches"),
              courier_user.post(f"{org}/shipments/{shipment['id']}/transitions", {"status": "picked_up"}),
              courier_user.post(f"{org}/shipments/{shipment['id']}/events", {"event_type": "note", "description": "x"}),courier_user.post(f"{org}/couriers", {"full_name": "Me"}),
              courier_user.post(f"{org}/vehicles", {"registration_number": "X1", "vehicle_type": "van",
                                                    "capacity_value": 1}),
              courier_user.post(f"{org}/shipments", {}),
              courier_user.post(f"{org}/dispatches", {}),
              courier_user.post(f"{org}/shipments/{shipment['id']}/cancel", {"reason": "no"}),
              courier_user.post(f"{org}/invitations", {"email": "z@example.com", "role": "viewer"}),
              courier_user.patch(org, {"name": "Mine"}),
              courier_user.get(f"{org}/couriers")]
    assert [r.status_code for r in denied] == [403] * len(denied)
    # Without a linked courier profile the courier app refuses too.
    r = courier_user.get(f"{org}/courier/dispatches")
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_a_courier"


def test_viewer_and_finance_are_read_only_for_operations(make_user):
    owner = make_user("Viewer Org")
    viewer, finance = make_user(None), make_user(None)
    owner.invite_and_join(viewer, "viewer")
    owner.invite_and_join(finance, "finance_manager")
    s = owner.create_shipment()
    assert viewer.get(f"{viewer.org}/shipments").status_code == 200
    assert viewer.post(f"{viewer.org}/shipments/{s['id']}/transitions", {"status": "picked_up"}).status_code == 403
    assert viewer.post("/api/reset").status_code == 403  # planner writes need planning.manage
    assert viewer.get("/api/state").status_code == 200
    assert finance.get(f"{finance.org}/couriers").status_code == 403
    assert finance.get(f"{finance.org}/shipments").status_code == 200


def test_platform_admin_is_cli_only_and_sees_metadata(make_user, app):
    regular = make_user("Platform Org")
    assert regular.get("/api/v1/platform/organizations").status_code == 403
    from sqlalchemy import update
    from app.db.identity import User
    with app.state.services.sessions.begin() as session:
        session.execute(update(User).where(User.email == regular.email).values(is_platform_admin=True))
    listing = regular.get("/api/v1/platform/organizations?limit=200")
    assert listing.status_code == 200
    other = make_user("Suspend Me")
    r = regular.patch(f"/api/v1/platform/organizations/{other.org_id}/status", {"status": "suspended"})
    assert r.status_code == 200
    blocked = other.get(f"{other.org}/shipments")
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "organization_inactive"
    # Platform admin status does not grant tenant data access.
    regular.org_id = other.org_id
    assert regular.get(f"{regular.org}/shipments").status_code == 404


def test_audit_log_records_membership_changes(make_user):
    owner = make_user("Audit Org")
    member = make_user(None)
    mid = owner.invite_and_join(member, "viewer")
    owner.patch(f"{owner.org}/members/{mid}", {"role": "dispatcher"})
    actions = [e["action"] for e in owner.get(f"{owner.org}/audit-events").json()["items"]]
    for expected in ("organization.created", "invitation.created", "invitation.accepted", "membership.role_changed"):
        assert expected in actions


def test_unknown_and_malformed_org_ids_are_404(make_user):
    user = make_user("Ids Org")
    assert user.get("/api/v1/organizations/not-a-uuid/shipments").status_code == 404
    assert user.get("/api/v1/organizations/00000000-0000-0000-0000-000000000000/shipments").status_code == 404
    assert user.get("/api/state", headers={"X-Organization-Id": "not-a-uuid"}).status_code == 404
    assert user.get("/api/state", headers={"X-Organization-Id": ""}).status_code == 400
