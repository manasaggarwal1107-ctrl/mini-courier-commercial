"""Role-based access control: the single source of truth for role -> permission mapping.

Every backend authorization decision goes through ``permissions_for(role)``; the
frontend only receives the resolved permission list to hide controls it cannot use.
"""
from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    OPERATIONS_MANAGER = "operations_manager"
    DISPATCHER = "dispatcher"
    COURIER = "courier"
    FINANCE_MANAGER = "finance_manager"
    VIEWER = "viewer"


class Permission(StrEnum):
    ORGANIZATION_VIEW = "organization.view"
    ORGANIZATION_MANAGE = "organization.manage"
    ORGANIZATION_OWNERSHIP = "organization.ownership"
    MEMBERS_VIEW = "members.view"
    MEMBERS_MANAGE = "members.manage"
    SHIPMENTS_VIEW = "shipments.view"
    SHIPMENTS_CREATE = "shipments.create"
    SHIPMENTS_UPDATE = "shipments.update"
    SHIPMENTS_CANCEL = "shipments.cancel"
    SHIPMENTS_TRACK = "shipments.track"
    COURIERS_VIEW = "couriers.view"
    COURIERS_MANAGE = "couriers.manage"
    VEHICLES_VIEW = "vehicles.view"
    VEHICLES_MANAGE = "vehicles.manage"
    DISPATCH_VIEW = "dispatch.view"
    DISPATCH_MANAGE = "dispatch.manage"
    PLANNING_VIEW = "planning.view"
    PLANNING_MANAGE = "planning.manage"
    ANALYTICS_VIEW = "analytics.view"
    BILLING_VIEW = "billing.view"
    BILLING_MANAGE = "billing.manage"
    # Wave 2
    COURIER_OPERATE = "courier.operate"        # courier app: ONLY the caller's own assigned dispatches
    CUSTOMERS_VIEW = "customers.view"
    CUSTOMERS_MANAGE = "customers.manage"
    # Phases 13-15
    INSIGHTS_VIEW = "insights.view"                # AI-assisted ETA risk, triage, analytics questions
    SUBSCRIPTION_VIEW = "subscription.view"        # plan, entitlements, usage
    SUBSCRIPTION_MANAGE = "subscription.manage"    # change plan, cancel, support access, closure/export requests
    INTEGRATIONS_MANAGE = "integrations.manage"    # API keys, webhooks


P = Permission
_ALL = frozenset(Permission)
_OPERATIONS = frozenset({
    P.ORGANIZATION_VIEW, P.MEMBERS_VIEW,
    P.SHIPMENTS_VIEW, P.SHIPMENTS_CREATE, P.SHIPMENTS_UPDATE, P.SHIPMENTS_CANCEL, P.SHIPMENTS_TRACK,
    P.COURIERS_VIEW, P.COURIERS_MANAGE, P.VEHICLES_VIEW, P.VEHICLES_MANAGE,
    P.DISPATCH_VIEW, P.DISPATCH_MANAGE, P.PLANNING_VIEW, P.PLANNING_MANAGE, P.ANALYTICS_VIEW,
    P.CUSTOMERS_VIEW, P.CUSTOMERS_MANAGE, P.INSIGHTS_VIEW, P.SUBSCRIPTION_VIEW,
})

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _ALL,
    Role.ADMIN: _ALL - {P.ORGANIZATION_OWNERSHIP},
    Role.OPERATIONS_MANAGER: _OPERATIONS,
    Role.DISPATCHER: frozenset({
        P.ORGANIZATION_VIEW, P.SHIPMENTS_VIEW, P.SHIPMENTS_CREATE, P.SHIPMENTS_UPDATE, P.SHIPMENTS_TRACK,
        P.COURIERS_VIEW, P.VEHICLES_VIEW, P.DISPATCH_VIEW, P.DISPATCH_MANAGE,
        P.PLANNING_VIEW, P.PLANNING_MANAGE, P.CUSTOMERS_VIEW, P.INSIGHTS_VIEW,
    }),
    # Wave 2 security fix: couriers no longer receive organization-wide shipment or
    # dispatch visibility. Everything they can see or record goes through the courier
    # endpoints, which are scoped to dispatches assigned to their own courier profile.
    Role.COURIER: frozenset({P.ORGANIZATION_VIEW, P.COURIER_OPERATE}),
    Role.FINANCE_MANAGER: frozenset({
        P.ORGANIZATION_VIEW, P.MEMBERS_VIEW, P.SHIPMENTS_VIEW, P.ANALYTICS_VIEW, P.BILLING_VIEW, P.BILLING_MANAGE,
        P.CUSTOMERS_VIEW, P.INSIGHTS_VIEW, P.SUBSCRIPTION_VIEW,
    }),
    Role.VIEWER: frozenset({
        P.ORGANIZATION_VIEW, P.SHIPMENTS_VIEW, P.COURIERS_VIEW, P.VEHICLES_VIEW, P.DISPATCH_VIEW, P.PLANNING_VIEW,
    }),
}

# Used only to decide who may manage whose membership; permissions decide everything else.
ROLE_RANK: dict[Role, int] = {
    Role.OWNER: 100, Role.ADMIN: 80, Role.OPERATIONS_MANAGER: 60, Role.FINANCE_MANAGER: 50,
    Role.DISPATCHER: 40, Role.COURIER: 20, Role.VIEWER: 10,
}

ROLE_LABELS: dict[Role, str] = {
    Role.OWNER: "Organization owner", Role.ADMIN: "Organization administrator",
    Role.OPERATIONS_MANAGER: "Operations manager", Role.DISPATCHER: "Dispatcher", Role.COURIER: "Courier",
    Role.FINANCE_MANAGER: "Finance manager", Role.VIEWER: "Read-only viewer",
}


def permissions_for(role: str) -> frozenset[Permission]:
    try:
        return ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return frozenset()


def can_assign_role(actor_role: str, target_role: str) -> bool:
    """An actor may only grant a role whose permissions they already hold in full.

    The owner role additionally requires the ownership permission, so admins can
    never create owners and nobody can escalate beyond their own privileges.
    """
    actor, target = Role(actor_role), Role(target_role)
    if target is Role.OWNER:
        return P.ORGANIZATION_OWNERSHIP in ROLE_PERMISSIONS[actor]
    return P.MEMBERS_MANAGE in ROLE_PERMISSIONS[actor] and ROLE_PERMISSIONS[target] <= ROLE_PERMISSIONS[actor]


def can_manage_member(actor_role: str, target_role: str) -> bool:
    """Owners may manage anyone (subject to last-owner protection); others only lower ranks."""
    actor, target = Role(actor_role), Role(target_role)
    if P.MEMBERS_MANAGE not in ROLE_PERMISSIONS[actor]:
        return False
    if actor is Role.OWNER:
        return True
    return ROLE_RANK[target] < ROLE_RANK[actor]
