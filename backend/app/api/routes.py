"""Versioned commercial API route table (``/api/v1``).

Reading this table is enough to audit authentication, tenant scoping and the
coarse permission of every endpoint. Data-dependent checks (role-assignment
rules, per-target shipment transition permissions) live in the services.
"""
from __future__ import annotations

from typing import Callable

from starlette.routing import Route

from ..core.permissions import Permission as P
from .. import payments
from ..services import (analytics, commercial, courier_ops, customers, dispatch, finance, fleet, identity, insights,
                        integrations, live_ops, organizations, platform_admin, portal, public_tracking, routing, shipments)
from .framework import Services, endpoint

ORG = "/api/v1/organizations/{org_id}"
PORTAL = "/api/v1/portal/{org_id}"


def build_routes(services: Callable[[], Services]) -> list[Route]:
    def r(path, methods, handler, auth="required", tenant=False, permission=None, exempt=False,
          any_member=False, api=False):
        return endpoint(services, path, methods, handler, auth=auth, tenant=tenant, permission=permission,
                        commercial_exempt=exempt, any_member=any_member, api_keys=api)

    def t(path, methods, handler, permission=None, exempt=False, any_member=False, api=False):
        # exempt=True: allowed even when the subscription does not allow new work (account
        # management, leaving, revoking access, closing out) - reads are never gated.
        # api=True: organization API keys may call it (default: denied). See framework.endpoint.
        return r(ORG + path, methods, handler, tenant=True, permission=permission, exempt=exempt,
                 any_member=any_member, api=api)

    return [
        # ---- authentication & account
        r("/api/v1/auth/register", ["POST"], identity.register, auth="none"),
        r("/api/v1/auth/login", ["POST"], identity.login, auth="none"),
        r("/api/v1/auth/refresh", ["POST"], identity.refresh, auth="none"),
        r("/api/v1/auth/logout", ["POST"], identity.logout, auth="optional"),
        r("/api/v1/auth/logout-all", ["POST"], identity.logout_all),
        r("/api/v1/auth/sessions", ["GET"], identity.list_sessions),
        r("/api/v1/auth/sessions/{session_id}", ["DELETE"], identity.revoke_session),
        r("/api/v1/auth/me", ["GET"], identity.me),
        r("/api/v1/auth/me", ["PATCH"], identity.update_profile),
        r("/api/v1/auth/password/forgot", ["POST"], identity.forgot_password, auth="none"),
        r("/api/v1/auth/password/reset", ["POST"], identity.reset_password, auth="none"),
        r("/api/v1/auth/password/change", ["POST"], identity.change_password),
        r("/api/v1/auth/email/verify", ["POST"], identity.verify_email, auth="none"),
        r("/api/v1/auth/email/resend", ["POST"], identity.resend_verification),
        r("/api/v1/invitations/accept", ["POST"], organizations.accept_invitation),

        # ---- organizations & membership
        r("/api/v1/organizations", ["GET"], organizations.list_my_organizations),
        r("/api/v1/organizations", ["POST"], organizations.create_organization),
        t("", ["GET"], organizations.get_organization, P.ORGANIZATION_VIEW),
        t("", ["PATCH"], organizations.update_organization, P.ORGANIZATION_MANAGE),
        t("/roles", ["GET"], organizations.roles_matrix, P.ORGANIZATION_VIEW),
        t("/members", ["GET"], organizations.list_members, P.MEMBERS_VIEW),
        t("/members/{membership_id}", ["PATCH"], organizations.update_member, P.MEMBERS_MANAGE),
        t("/members/{membership_id}", ["DELETE"], organizations.revoke_member, P.MEMBERS_MANAGE, exempt=True),
        t("/leave", ["POST"], organizations.leave_organization, exempt=True, any_member=True),
        t("/invitations", ["GET"], organizations.list_invitations, P.MEMBERS_MANAGE),
        t("/invitations", ["POST"], organizations.create_invitation, P.MEMBERS_MANAGE),
        t("/invitations/{invitation_id}", ["DELETE"], organizations.revoke_invitation, P.MEMBERS_MANAGE, exempt=True),
        t("/audit-events", ["GET"], organizations.list_audit_events, P.ORGANIZATION_MANAGE),

        # ---- shipments, parcels, tracking
        t("/shipments", ["GET"], shipments.list_shipments, P.SHIPMENTS_VIEW, api=True),
        t("/shipments", ["POST"], shipments.create_shipment, P.SHIPMENTS_CREATE, api=True),
        t("/shipments/bulk", ["POST"], shipments.bulk_create, P.SHIPMENTS_CREATE, api=True),
        t("/shipments/options", ["GET"], shipments.options, P.SHIPMENTS_VIEW, api=True),
        t("/shipments/by-tracking/{tracking_number}", ["GET"], shipments.get_by_tracking, P.SHIPMENTS_VIEW, api=True),
        t("/shipments/{shipment_id}", ["GET"], shipments.get_shipment, P.SHIPMENTS_VIEW, api=True),
        t("/shipments/{shipment_id}", ["PATCH"], shipments.update_shipment, P.SHIPMENTS_UPDATE, api=True),
        # Target-specific permission (track / update / cancel) is enforced in the service.
        t("/shipments/{shipment_id}/transitions", ["POST"], shipments.transition_shipment, P.SHIPMENTS_VIEW),
        t("/shipments/{shipment_id}/cancel", ["POST"], shipments.cancel_shipment, P.SHIPMENTS_CANCEL),
        t("/shipments/{shipment_id}/events", ["GET"], shipments.list_events, P.SHIPMENTS_VIEW, api=True),
        t("/shipments/{shipment_id}/events", ["POST"], shipments.add_event, P.SHIPMENTS_TRACK),
        t("/shipments/{shipment_id}/parcels", ["GET"], shipments.list_parcels, P.SHIPMENTS_VIEW, api=True),
        t("/shipments/{shipment_id}/parcels", ["POST"], shipments.add_parcel, P.SHIPMENTS_UPDATE),
        t("/shipments/{shipment_id}/parcels/{parcel_id}", ["PATCH"], shipments.update_parcel, P.SHIPMENTS_UPDATE),
        t("/shipments/{shipment_id}/parcels/{parcel_id}", ["DELETE"], shipments.delete_parcel, P.SHIPMENTS_UPDATE),

        # ---- fleet
        t("/couriers", ["GET"], fleet.list_couriers, P.COURIERS_VIEW),
        t("/couriers", ["POST"], fleet.create_courier, P.COURIERS_MANAGE),
        t("/couriers/{courier_id}", ["GET"], fleet.get_courier, P.COURIERS_VIEW),
        t("/couriers/{courier_id}", ["PATCH"], fleet.update_courier, P.COURIERS_MANAGE),
        t("/couriers/{courier_id}/availability", ["POST"], fleet.set_courier_availability, P.COURIERS_MANAGE),
        t("/vehicles", ["GET"], fleet.list_vehicles, P.VEHICLES_VIEW),
        t("/vehicles", ["POST"], fleet.create_vehicle, P.VEHICLES_MANAGE),
        t("/vehicles/{vehicle_id}", ["GET"], fleet.get_vehicle, P.VEHICLES_VIEW),
        t("/vehicles/{vehicle_id}", ["PATCH"], fleet.update_vehicle, P.VEHICLES_MANAGE),
        t("/vehicles/{vehicle_id}/availability", ["POST"], fleet.set_vehicle_availability, P.VEHICLES_MANAGE),

        # ---- dispatch
        t("/dispatches", ["GET"], dispatch.list_dispatches, P.DISPATCH_VIEW, api=True),
        t("/dispatches", ["POST"], dispatch.create_dispatch, P.DISPATCH_MANAGE),
        t("/dispatches/options", ["GET"], dispatch.dispatch_options, P.DISPATCH_VIEW),
        t("/dispatches/{dispatch_id}", ["GET"], dispatch.get_dispatch, P.DISPATCH_VIEW, api=True),
        t("/dispatches/{dispatch_id}", ["PATCH"], dispatch.update_dispatch, P.DISPATCH_MANAGE),
        t("/dispatches/{dispatch_id}/transitions", ["POST"], dispatch.transition_dispatch, P.DISPATCH_MANAGE),
        t("/dispatches/{dispatch_id}/assignments", ["POST"], dispatch.assign_shipments, P.DISPATCH_MANAGE),
        t("/dispatches/{dispatch_id}/assignments/{shipment_id}", ["DELETE"], dispatch.remove_assignment,
          P.DISPATCH_MANAGE),

        # ---- route optimisation (Phase 06)
        t("/depots", ["GET"], routing.list_depots, P.DISPATCH_VIEW),
        t("/depots", ["POST"], routing.create_depot, P.VEHICLES_MANAGE),
        t("/depots/{depot_id}", ["PATCH"], routing.update_depot, P.VEHICLES_MANAGE),
        t("/route-plans", ["GET"], routing.list_plans, P.DISPATCH_VIEW),
        t("/route-plans", ["POST"], routing.create_plan, P.DISPATCH_MANAGE),
        t("/route-plans/compare", ["GET"], routing.compare_plans, P.DISPATCH_VIEW),
        t("/route-plans/{plan_id}", ["GET"], routing.get_plan, P.DISPATCH_VIEW),
        t("/route-plans/{plan_id}/accept", ["POST"], routing.accept_plan, P.DISPATCH_MANAGE),
        t("/route-plans/{plan_id}/reject", ["POST"], routing.reject_plan, P.DISPATCH_MANAGE),
        t("/dispatches/{dispatch_id}/reoptimize", ["POST"], routing.reoptimize_dispatch, P.DISPATCH_MANAGE),
        t("/dispatches/{dispatch_id}/route", ["GET"], routing.dispatch_route, P.DISPATCH_VIEW, api=True),

        # ---- delivery operations (Phase 07). Courier routes are scoped in the service to
        # dispatches assigned to the caller's own courier profile.
        t("/courier/me", ["GET"], courier_ops.my_profile, P.COURIER_OPERATE),
        t("/courier/dispatches", ["GET"], courier_ops.my_dispatches, P.COURIER_OPERATE),
        t("/courier/dispatches/{dispatch_id}", ["GET"], courier_ops.my_dispatch, P.COURIER_OPERATE),
        t("/courier/dispatches/{dispatch_id}/actions", ["POST"], courier_ops.courier_action, P.COURIER_OPERATE),
        t("/courier/dispatches/{dispatch_id}/sync", ["POST"], courier_ops.courier_sync, P.COURIER_OPERATE),
        t("/courier/proof-files", ["POST"], courier_ops.upload_proof_file, P.COURIER_OPERATE),
        t("/shipments/{shipment_id}/proof", ["GET"], courier_ops.get_proof, P.SHIPMENTS_VIEW),
        t("/shipments/{shipment_id}/proof/files/{object_id}", ["GET"], courier_ops.get_proof_file, P.SHIPMENTS_VIEW),
        t("/dispatches/{dispatch_id}/timeline", ["GET"], courier_ops.dispatch_timeline, P.DISPATCH_VIEW, api=True),
        t("/operations/live", ["GET"], live_ops.live_board, P.DISPATCH_VIEW),
        t("/operations/exceptions", ["GET"], live_ops.list_exceptions, P.DISPATCH_VIEW),
        t("/operations/exceptions/{exception_id}/resolve", ["POST"], live_ops.resolve_exception, P.DISPATCH_MANAGE),
        r("/api/v1/public/tracking/{tracking_number}", ["GET"], public_tracking.track, auth="none"),

        # ---- customers (Phase 08, staff side)
        t("/customers", ["GET"], customers.list_customers, P.CUSTOMERS_VIEW),
        t("/customers", ["POST"], customers.create_customer, P.CUSTOMERS_MANAGE),
        t("/customers/{customer_id}", ["GET"], customers.get_customer, P.CUSTOMERS_VIEW),
        t("/customers/{customer_id}", ["PATCH"], customers.update_customer, P.CUSTOMERS_MANAGE),
        t("/customers/{customer_id}/invitations", ["POST"], customers.invite_portal_user, P.CUSTOMERS_MANAGE),
        t("/customers/{customer_id}/accounts/{account_id}", ["DELETE"], customers.revoke_portal_account,
          P.CUSTOMERS_MANAGE),

        # ---- customer portal (Phase 08). Context = the caller's own customer account only;
        # staff permissions do not apply here (see services/portal.py).
        r("/api/v1/portal/accounts", ["GET"], portal.my_accounts),
        r("/api/v1/portal/invitations/accept", ["POST"], portal.accept_invitation),
        r(PORTAL + "/dashboard", ["GET"], portal.dashboard),
        r(PORTAL + "/shipments", ["GET"], portal.list_shipments),
        r(PORTAL + "/shipments", ["POST"], portal.request_shipment),
        r(PORTAL + "/shipments/{shipment_id}", ["GET"], portal.get_shipment),
        r(PORTAL + "/shipments/{shipment_id}/cancel", ["POST"], portal.cancel_shipment),
        r(PORTAL + "/account", ["GET"], portal.get_account),
        r(PORTAL + "/account", ["PATCH"], portal.update_account),
        r(PORTAL + "/invoices", ["GET"], finance.portal_invoices),
        r(PORTAL + "/invoices/{invoice_id}", ["GET"], finance.portal_invoice),
        r(PORTAL + "/invoices/{invoice_id}/pdf", ["GET"], finance.portal_invoice_pdf),
        r(PORTAL + "/payments", ["GET"], finance.portal_payments),

        # ---- finance (Phase 09)
        t("/tax-rates", ["GET"], finance.list_tax_rates, P.BILLING_VIEW),
        t("/tax-rates", ["POST"], finance.create_tax_rate, P.BILLING_MANAGE),
        t("/tax-rates/{tax_rate_id}", ["PATCH"], finance.update_tax_rate, P.BILLING_MANAGE),
        t("/pricing-zones", ["GET"], finance.list_zones, P.BILLING_VIEW),
        t("/pricing-zones", ["POST"], finance.create_zone, P.BILLING_MANAGE),
        t("/rate-cards", ["GET"], finance.list_rate_cards, P.BILLING_VIEW),
        t("/rate-cards", ["POST"], finance.create_rate_card, P.BILLING_MANAGE),
        t("/rate-cards/{rate_card_id}", ["PATCH"], finance.update_rate_card, P.BILLING_MANAGE),
        t("/pricing/quote", ["POST"], finance.quote, P.BILLING_VIEW),
        t("/shipments/{shipment_id}/charges", ["GET"], finance.list_charges, P.BILLING_VIEW),
        t("/shipments/{shipment_id}/charges", ["POST"], finance.create_charge, P.BILLING_MANAGE),
        t("/billing/uninvoiced", ["GET"], finance.uninvoiced, P.BILLING_VIEW),
        t("/invoices", ["GET"], finance.list_invoices, P.BILLING_VIEW),
        t("/invoices", ["POST"], finance.create_invoice, P.BILLING_MANAGE),
        t("/invoices/{invoice_id}", ["GET"], finance.get_invoice, P.BILLING_VIEW),
        t("/invoices/{invoice_id}", ["DELETE"], finance.delete_draft, P.BILLING_MANAGE),
        t("/invoices/{invoice_id}/issue", ["POST"], finance.issue_invoice, P.BILLING_MANAGE),
        t("/invoices/{invoice_id}/void", ["POST"], finance.void_invoice, P.BILLING_MANAGE),
        t("/invoices/{invoice_id}/credit-notes", ["POST"], finance.create_credit_note, P.BILLING_MANAGE),
        t("/invoices/{invoice_id}/pdf", ["GET"], finance.invoice_pdf, P.BILLING_VIEW),
        t("/payments", ["GET"], finance.list_payments, P.BILLING_VIEW),
        t("/payments", ["POST"], finance.create_payment, P.BILLING_MANAGE, exempt=True),   # collecting existing receivables
        t("/payments/{payment_id}", ["GET"], finance.get_payment, P.BILLING_VIEW),
        t("/payments/{payment_id}/allocations", ["POST"], finance.allocate_payment, P.BILLING_MANAGE),
        t("/payments/{payment_id}/void", ["POST"], finance.void_payment, P.BILLING_MANAGE),
        t("/payments/{payment_id}/refunds", ["POST"], finance.refund_payment, P.BILLING_MANAGE),
        r("/api/v1/webhooks/payments/{provider}", ["POST"], payments.webhook, auth="none"),

        # ---- analytics & exports (Phase 10). Finance analytics additionally need billing.view;
        # each export enforces its own permissions in the service.
        t("/analytics/operations", ["GET"], analytics.operations, P.ANALYTICS_VIEW, api=True),
        t("/analytics/finance", ["GET"], analytics.finance, P.BILLING_VIEW),
        t("/analytics/customers", ["GET"], analytics.customers, P.ANALYTICS_VIEW, api=True),
        t("/analytics/fleet", ["GET"], analytics.fleet, P.ANALYTICS_VIEW, api=True),
        t("/exports/{report}", ["GET"], analytics.export, P.ANALYTICS_VIEW, api=True),

        # ---- AI-assisted operations (Phase 13). Advisory; effects only after human approval.
        t("/insights/eta-risk", ["GET"], insights.eta_risk_view, P.INSIGHTS_VIEW),
        t("/insights/exceptions/{exception_id}/triage", ["POST"], insights.triage_exception, P.INSIGHTS_VIEW),
        t("/insights/recommendations/{recommendation_id}/decision", ["POST"], insights.decide, P.INSIGHTS_VIEW),
        t("/insights/questions", ["POST"], insights.ask, P.INSIGHTS_VIEW),
        t("/insights/forecast", ["GET"], insights.volume_forecast, P.INSIGHTS_VIEW),
        t("/insights/audit", ["GET"], insights.audit_trail, P.INSIGHTS_VIEW),

        # ---- integrations (Phase 14)
        t("/api-keys", ["GET"], integrations.list_api_keys, P.INTEGRATIONS_MANAGE),
        t("/api-keys", ["POST"], integrations.create_api_key, P.INTEGRATIONS_MANAGE),
        t("/api-keys/{key_id}", ["DELETE"], integrations.revoke_api_key, P.INTEGRATIONS_MANAGE, exempt=True),
        t("/webhooks", ["GET"], integrations.list_webhooks, P.INTEGRATIONS_MANAGE),
        t("/webhooks", ["POST"], integrations.create_webhook, P.INTEGRATIONS_MANAGE),
        t("/webhooks/{webhook_id}", ["PATCH"], integrations.update_webhook, P.INTEGRATIONS_MANAGE, exempt=True),
        t("/webhooks/{webhook_id}/rotate-secret", ["POST"], integrations.rotate_webhook_secret, P.INTEGRATIONS_MANAGE),
        t("/webhooks/{webhook_id}/deliveries", ["GET"], integrations.webhook_deliveries, P.INTEGRATIONS_MANAGE),
        t("/webhooks/{webhook_id}/test", ["POST"], integrations.send_test_event, P.INTEGRATIONS_MANAGE),

        # ---- subscription, entitlements, usage, account administration (Phase 15)
        r("/api/v1/plans", ["GET"], commercial.list_plans),
        t("/subscription", ["GET"], commercial.subscription_view, P.SUBSCRIPTION_VIEW),
        t("/subscription/plan", ["POST"], commercial.change_plan, P.SUBSCRIPTION_MANAGE, exempt=True),
        t("/subscription/cancel", ["POST"], commercial.cancel_subscription, P.SUBSCRIPTION_MANAGE, exempt=True),
        t("/support-access", ["GET"], commercial.list_support_grants, P.SUBSCRIPTION_MANAGE),
        t("/support-access", ["POST"], commercial.grant_support_access, P.SUBSCRIPTION_MANAGE, exempt=True),
        t("/support-access/{grant_id}", ["DELETE"], commercial.revoke_support_grant, P.SUBSCRIPTION_MANAGE, exempt=True),
        t("/requests", ["GET"], commercial.list_org_requests, P.SUBSCRIPTION_MANAGE),
        t("/requests", ["POST"], commercial.create_org_request, P.SUBSCRIPTION_MANAGE, exempt=True),
        t("/data-export", ["GET"], commercial.export_organization_data, P.ORGANIZATION_MANAGE),
        r("/api/v1/webhooks/billing/{provider}", ["POST"], commercial.billing_webhook, auth="none"),

        # ---- platform operations (metadata only, never tenant business data)
        r("/api/v1/platform/overview", ["GET"], platform_admin.overview),
        r("/api/v1/platform/security-events", ["GET"], platform_admin.security_events),
        r("/api/v1/platform/metrics", ["GET"], platform_admin.metrics),
        r("/api/v1/platform/organizations/{org_id}/subscription", ["PATCH"], platform_admin.set_subscription_status),
        r("/api/v1/platform/organizations/{org_id}/support/shipments", ["GET"], platform_admin.support_shipments),
        r("/api/v1/platform/organizations", ["GET"], organizations.platform_list_organizations),
        r("/api/v1/platform/organizations/{org_id}/status", ["PATCH"], organizations.platform_set_status),
    ]
