// Shapes exchanged with the commercial /api/v1 endpoints (see backend/app/services/*.py).

export interface Page<T> { items: T[]; pagination: { limit: number; offset: number; total: number } }

export interface OrgSummary { id: string; name: string; slug: string; status: string; timezone: string }
export interface Membership {
  membership_id: string; role: string; role_label: string; status: string; permissions: string[]; organization: OrgSummary;
}
export interface UserInfo {
  id: string; email: string; full_name: string; status: string; email_verified: boolean;
  last_login_at: string | null; is_platform_admin: boolean; created_at: string | null;
}
export interface CustomerAccountRef { organization: { id: string; name: string }; customer: { id: string; name: string; status: string }; role: string }
export interface Me {
  user: UserInfo; memberships: Membership[]; customer_accounts?: CustomerAccountRef[]; csrf_token: string;
  email_delivery: 'configured' | 'dev_outbox' | 'not_configured';
}

export interface Organization extends OrgSummary {
  contact_email: string | null; contact_phone: string | null; country_code: string | null;
  settings: { default_currency?: string; default_service_type?: string }; created_at: string; updated_at: string;
}
export interface Member {
  membership_id: string; user: { id: string; email: string; full_name: string; status: string };
  role: string; role_label: string; status: string; joined_at: string; revoked_at: string | null;
}
export interface Invitation { id: string; email: string; role: string; role_label: string; state: string; expires_at: string; created_at: string }
export interface RoleInfo { role: string; label: string; permissions: string[] }
export interface AuditEvent { id: string; action: string; actor_email: string | null; target_type: string | null; target_id: string | null; details: Record<string, unknown>; created_at: string }

export type ShipmentStatus = 'draft' | 'requested' | 'created' | 'awaiting_pickup' | 'picked_up' | 'at_facility' | 'in_transit'
  | 'out_for_delivery' | 'delivered' | 'delivery_failed' | 'returned' | 'cancelled';

export interface Address {
  contact_name: string; company?: string | null; phone?: string | null; email?: string | null;
  line1: string; line2?: string | null; city: string; region?: string | null; postal_code?: string | null;
  country_code: string; latitude?: number | null; longitude?: number | null;
}
export interface ShipmentParcel {
  id: string; sequence: number; package_type: string; description: string | null; weight_kg: number;
  length_cm: number | null; width_cm: number | null; height_cm: number | null; fragile: boolean;
  handling_instructions: string | null; declared_value_minor: number | null;
}
export interface ShipmentSummary {
  id: string; tracking_number: string; reference: string | null; status: ShipmentStatus; service_type: string; priority: string;
  sender: { contact_name: string; city: string; country_code: string };
  recipient: { contact_name: string; city: string; country_code: string };
  parcel_count: number; total_weight_kg: number; expected_delivery_at: string | null; created_at: string; updated_at: string;
}
export interface Shipment extends Omit<ShipmentSummary, 'sender' | 'recipient'> {
  sender: Address; recipient: Address; currency: string; declared_value_minor: number | null;
  delivery_instructions: string | null; expected_pickup_at: string | null; picked_up_at: string | null;
  delivered_at: string | null; cancelled_at: string | null; cancellation_reason: string | null; version: number;
  editable: boolean; allowed_transitions: ShipmentStatus[]; parcels: ShipmentParcel[];
  dispatch: { dispatch_id: string; reference: string; status: string } | null;
}
export interface ShipmentEvent {
  id: string; event_type: string; status_from: string | null; status_to: string | null; occurred_at: string; recorded_at: string;
  location_text: string | null; latitude: number | null; longitude: number | null; description: string | null; source: string;
  actor_user_id: string | null;
}

export interface Courier {
  id: string; full_name: string; phone: string | null; email: string | null; employment_type: string;
  employment_status: string; availability: string; user_id: string | null; notes: string | null; version: number;
  active_dispatch?: { id: string; reference: string; status: string } | null;
}
export interface Vehicle {
  id: string; registration_number: string; vehicle_type: string; capacity_value: number; capacity_unit: string;
  make: string | null; model: string | null; status: string; availability: string; maintenance_notes: string | null; version: number;
  active_dispatch?: { id: string; reference: string; status: string } | null;
}

export interface DispatchSummary {
  id: string; reference: string; status: string; planned_departure_at: string | null; actual_departure_at: string | null;
  completed_at: string | null; cancelled_at: string | null;
  courier: { id: string; full_name: string; availability: string } | null;
  vehicle: { id: string; registration_number: string; vehicle_type: string; availability: string } | null;
  shipment_count: number; created_at: string;
}
export interface Dispatch extends DispatchSummary {
  notes: string | null; version: number; editable: boolean; allowed_transitions: string[];
  load: { shipments: number; parcels: number; weight_kg: number; volume_m3: number; parcels_without_dimensions: number };
  capacity: { unit: string | null; capacity: number | null; used: number | null; utilisation_pct: number | null; verifiable: boolean; exceeded?: boolean };
  assignments: { id: string; status: string; sequence: number | null; assigned_at: string; removed_at: string | null; removal_reason: string | null; shipment: ShipmentSummary }[];
}
