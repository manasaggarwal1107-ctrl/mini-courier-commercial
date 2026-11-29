"""Finance (Phase 09): tax rates/components, pricing zones and rate cards, shipment
pricing snapshots, gap-free document sequences, invoices/lines/line taxes, credit
notes, manual payments, payment allocations and refunds.

Additive only (new tables). PostgreSQL triggers preserve financial history:
issued invoices and their lines are immutable apart from balance/status/void
fields; credit notes and refunds are immutable; payments/allocations/charges may
change status only. Downgrade drops the finance tables and is for development
rollback only (it would discard financial history).

Revision ID: 20261128_0008
Revises: 20261128_0007
Create Date: 2026-11-28
"""
from alembic import op
import sqlalchemy as sa


revision = '20261128_0008'
down_revision = '20261128_0007'
branch_labels = None
depends_on = None

INVOICE_MUTABLE = ["status", "amount_paid_minor", "amount_credited_minor", "balance_minor", "voided_at",
                   "void_reason", "version", "updated_at", "created_by_user_id", "issued_by_user_id"]
INVOICE_GUARD = """
CREATE OR REPLACE FUNCTION courier_invoice_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status = 'draft' THEN RETURN OLD; END IF;
        RAISE EXCEPTION 'issued invoice % cannot be deleted', OLD.number USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.status = 'draft' THEN RETURN NEW; END IF;
    IF (to_jsonb(NEW) - TG_ARGV) = (to_jsonb(OLD) - TG_ARGV) THEN RETURN NEW; END IF;
    RAISE EXCEPTION 'issued invoice % is immutable', OLD.number USING ERRCODE = 'integrity_constraint_violation';
END
$$ LANGUAGE plpgsql
"""
INVOICE_CHILD_GUARD = """
CREATE OR REPLACE FUNCTION courier_invoice_child_guard() RETURNS trigger AS $$
DECLARE parent_status text;
BEGIN
    SELECT status INTO parent_status FROM invoices
     WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.invoice_id ELSE NEW.invoice_id END;
    IF parent_status IS NULL OR parent_status = 'draft' THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    RAISE EXCEPTION '% of an issued invoice are immutable', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END
$$ LANGUAGE plpgsql
"""
# courier_guard_immutable(<mutable columns>) comes from 20261128_0005.
GUARDED = {
    "shipment_charges": ["status", "invoice_id", "voided_at", "void_reason", "priced_by_user_id"],
    "credit_notes": ["issued_by_user_id"],
    "refunds": ["recorded_by_user_id"],
    "payments": ["status", "voided_at", "voided_by_user_id", "void_reason", "recorded_by_user_id"],
    "payment_allocations": ["status", "reversed_at", "created_by_user_id"],
}


def _args(columns):
    return ", ".join(f"'{c}'" for c in columns)


def upgrade() -> None:
    op.create_table('document_sequences',
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('series', sa.String(length=8), nullable=False),
    sa.Column('year', sa.Integer(), nullable=False),
    sa.Column('next_number', sa.Integer(), nullable=False),
    sa.CheckConstraint("series IN ('INV', 'CN')", name='ck_document_sequences_series'),
    sa.CheckConstraint('next_number > 0', name='ck_document_sequences_next'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('organization_id', 'series', 'year')
    )
    op.create_table('pricing_zones',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'code', name='uq_pricing_zones_org_code'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_pricing_zones_org_id')
    )
    op.create_table('tax_rates',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('description', sa.String(length=500), nullable=True),
    sa.Column('active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'code', name='uq_tax_rates_org_code'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_tax_rates_org_id')
    )
    op.create_table('invoices',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('number', sa.String(length=32), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('issue_date', sa.Date(), nullable=True),
    sa.Column('due_date', sa.Date(), nullable=True),
    sa.Column('subtotal_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_minor', sa.BigInteger(), nullable=False),
    sa.Column('total_minor', sa.BigInteger(), nullable=False),
    sa.Column('amount_paid_minor', sa.BigInteger(), nullable=False),
    sa.Column('amount_credited_minor', sa.BigInteger(), nullable=False),
    sa.Column('balance_minor', sa.BigInteger(), nullable=False),
    sa.Column('billing_snapshot', sa.JSON(), nullable=False),
    sa.Column('notes', sa.String(length=1000), nullable=True),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('issued_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('issued_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('voided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('void_reason', sa.String(length=300), nullable=True),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("status = 'draft' OR number IS NOT NULL", name='ck_invoices_number_when_issued'),
    sa.CheckConstraint("status IN ('draft', 'issued', 'partially_paid', 'paid', 'void')", name='ck_invoices_status'),
    sa.CheckConstraint('balance_minor = total_minor - amount_paid_minor - amount_credited_minor', name='ck_invoices_balance'),
    sa.CheckConstraint('balance_minor >= 0 AND amount_paid_minor >= 0 AND amount_credited_minor >= 0', name='ck_invoices_non_negative'),
    sa.CheckConstraint('length(currency) = 3 AND currency = upper(currency)', name='ck_invoices_currency'),
    sa.CheckConstraint('total_minor = subtotal_minor + tax_minor', name='ck_invoices_total'),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['issued_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_invoices_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_invoices_org_id'),
    sa.UniqueConstraint('organization_id', 'number', name='uq_invoices_org_number')
    )
    op.create_index('ix_invoices_org_customer', 'invoices', ['organization_id', 'customer_id', 'issue_date'], unique=False)
    op.create_index('ix_invoices_org_status_due', 'invoices', ['organization_id', 'status', 'due_date'], unique=False)
    op.create_table('payments',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('method', sa.String(length=16), nullable=False),
    sa.Column('reference', sa.String(length=100), nullable=True),
    sa.Column('received_on', sa.Date(), nullable=False),
    sa.Column('amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('provider', sa.String(length=32), nullable=True),
    sa.Column('provider_reference', sa.String(length=100), nullable=True),
    sa.Column('notes', sa.String(length=500), nullable=True),
    sa.Column('recorded_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('voided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('voided_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('void_reason', sa.String(length=300), nullable=True),
    sa.CheckConstraint("method IN ('bank_transfer', 'upi', 'cash', 'cheque', 'card_manual', 'other')", name='ck_payments_method'),
    sa.CheckConstraint("source IN ('manual', 'gateway')", name='ck_payments_source'),
    sa.CheckConstraint("status IN ('recorded', 'void')", name='ck_payments_status'),
    sa.CheckConstraint('amount_minor > 0', name='ck_payments_amount'),
    sa.CheckConstraint('length(currency) = 3 AND currency = upper(currency)', name='ck_payments_currency'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_payments_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['recorded_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['voided_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_payments_org_id')
    )
    op.create_index('ix_payments_org_received', 'payments', ['organization_id', 'received_on'], unique=False)
    op.create_index('uq_payments_provider_reference', 'payments', ['organization_id', 'provider', 'provider_reference'], unique=True, postgresql_where=sa.text('provider_reference IS NOT NULL'), sqlite_where=sa.text('provider_reference IS NOT NULL'))
    op.create_table('pricing_zone_rules',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('zone_id', sa.Uuid(), nullable=False),
    sa.Column('country_code', sa.String(length=2), nullable=False),
    sa.Column('region', sa.String(length=100), nullable=True),
    sa.Column('city', sa.String(length=100), nullable=True),
    sa.Column('postal_prefix', sa.String(length=20), nullable=True),
    sa.CheckConstraint('length(country_code) = 2', name='ck_pricing_zone_rules_country'),
    sa.ForeignKeyConstraint(['organization_id', 'zone_id'], ['pricing_zones.organization_id', 'pricing_zones.id'], name='fk_pricing_zone_rules_zone', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_pricing_zone_rules_org_country', 'pricing_zone_rules', ['organization_id', 'country_code'], unique=False)
    op.create_table('rate_cards',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=True),
    sa.Column('service_type', sa.String(length=16), nullable=False),
    sa.Column('zone_id', sa.Uuid(), nullable=True),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('base_fee_minor', sa.BigInteger(), nullable=False),
    sa.Column('included_weight_g', sa.Integer(), nullable=False),
    sa.Column('weight_step_g', sa.Integer(), nullable=False),
    sa.Column('per_step_minor', sa.BigInteger(), nullable=False),
    sa.Column('per_parcel_minor', sa.BigInteger(), nullable=False),
    sa.Column('per_km_minor', sa.BigInteger(), nullable=True),
    sa.Column('volumetric_divisor', sa.Integer(), nullable=False),
    sa.Column('min_charge_minor', sa.BigInteger(), nullable=False),
    sa.Column('fragile_surcharge_minor', sa.BigInteger(), nullable=False),
    sa.Column('insurance_bps', sa.Integer(), nullable=False),
    sa.Column('tax_rate_id', sa.Uuid(), nullable=True),
    sa.Column('active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    sa.CheckConstraint("service_type IN ('standard', 'express', 'same_day', 'economy')", name='ck_rate_cards_service'),
    sa.CheckConstraint('base_fee_minor >= 0 AND per_step_minor >= 0 AND per_parcel_minor >= 0 AND min_charge_minor >= 0 AND fragile_surcharge_minor >= 0 AND (per_km_minor IS NULL OR per_km_minor >= 0)', name='ck_rate_cards_amounts'),
    sa.CheckConstraint('insurance_bps BETWEEN 0 AND 10000', name='ck_rate_cards_insurance'),
    sa.CheckConstraint('length(currency) = 3 AND currency = upper(currency)', name='ck_rate_cards_currency'),
    sa.CheckConstraint('volumetric_divisor BETWEEN 1000 AND 10000', name='ck_rate_cards_divisor'),
    sa.CheckConstraint('weight_step_g > 0 AND included_weight_g >= 0', name='ck_rate_cards_weights'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_rate_cards_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'tax_rate_id'], ['tax_rates.organization_id', 'tax_rates.id'], name='fk_rate_cards_tax_rate', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'zone_id'], ['pricing_zones.organization_id', 'pricing_zones.id'], name='fk_rate_cards_zone', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_rate_cards_org_id')
    )
    op.create_index('ix_rate_cards_lookup', 'rate_cards', ['organization_id', 'service_type', 'active'], unique=False)
    op.create_table('tax_rate_components',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('tax_rate_id', sa.Uuid(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=40), nullable=False),
    sa.Column('rate_bps', sa.Integer(), nullable=False),
    sa.CheckConstraint('rate_bps BETWEEN 0 AND 10000', name='ck_tax_rate_components_rate'),
    sa.ForeignKeyConstraint(['organization_id', 'tax_rate_id'], ['tax_rates.organization_id', 'tax_rates.id'], name='fk_tax_rate_components_rate', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tax_rate_id', 'sequence', name='uq_tax_rate_components_sequence')
    )
    op.create_table('credit_notes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('invoice_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=False),
    sa.Column('number', sa.String(length=32), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('subtotal_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_minor', sa.BigInteger(), nullable=False),
    sa.Column('total_minor', sa.BigInteger(), nullable=False),
    sa.Column('reason', sa.String(length=500), nullable=False),
    sa.Column('issue_date', sa.Date(), nullable=False),
    sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('issued_by_user_id', sa.Uuid(), nullable=True),
    sa.CheckConstraint('length(currency) = 3 AND currency = upper(currency)', name='ck_credit_notes_currency'),
    sa.CheckConstraint('total_minor > 0 AND subtotal_minor >= 0 AND tax_minor >= 0 AND total_minor = subtotal_minor + tax_minor', name='ck_credit_notes_amounts'),
    sa.ForeignKeyConstraint(['issued_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_credit_notes_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'invoice_id'], ['invoices.organization_id', 'invoices.id'], name='fk_credit_notes_invoice', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_credit_notes_org_id'),
    sa.UniqueConstraint('organization_id', 'number', name='uq_credit_notes_org_number')
    )
    op.create_table('payment_allocations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('invoice_id', sa.Uuid(), nullable=False),
    sa.Column('amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('reversed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('active', 'reversed')", name='ck_payment_allocations_status'),
    sa.CheckConstraint('amount_minor > 0', name='ck_payment_allocations_amount'),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['organization_id', 'invoice_id'], ['invoices.organization_id', 'invoices.id'], name='fk_payment_allocations_invoice', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'payment_id'], ['payments.organization_id', 'payments.id'], name='fk_payment_allocations_payment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_payment_allocations_org_invoice', 'payment_allocations', ['organization_id', 'invoice_id', 'status'], unique=False)
    op.create_index('ix_payment_allocations_org_payment', 'payment_allocations', ['organization_id', 'payment_id', 'status'], unique=False)
    op.create_table('refunds',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('payment_id', sa.Uuid(), nullable=False),
    sa.Column('amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('refunded_on', sa.Date(), nullable=False),
    sa.Column('method', sa.String(length=16), nullable=False),
    sa.Column('reference', sa.String(length=100), nullable=True),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('recorded_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("method IN ('bank_transfer', 'upi', 'cash', 'cheque', 'card_manual', 'other')", name='ck_refunds_method'),
    sa.CheckConstraint('amount_minor > 0', name='ck_refunds_amount'),
    sa.CheckConstraint('length(currency) = 3 AND currency = upper(currency)', name='ck_refunds_currency'),
    sa.ForeignKeyConstraint(['organization_id', 'payment_id'], ['payments.organization_id', 'payments.id'], name='fk_refunds_payment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['recorded_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_refunds_org_refunded', 'refunds', ['organization_id', 'refunded_on'], unique=False)
    op.create_table('shipment_charges',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('shipment_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('rate_card_id', sa.Uuid(), nullable=False),
    sa.Column('rate_card_snapshot', sa.JSON(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('service_type', sa.String(length=16), nullable=False),
    sa.Column('zone_code', sa.String(length=32), nullable=True),
    sa.Column('actual_weight_g', sa.Integer(), nullable=False),
    sa.Column('volumetric_weight_g', sa.Integer(), nullable=False),
    sa.Column('chargeable_weight_g', sa.Integer(), nullable=False),
    sa.Column('distance_m', sa.Integer(), nullable=True),
    sa.Column('lines', sa.JSON(), nullable=False),
    sa.Column('subtotal_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_minor', sa.BigInteger(), nullable=False),
    sa.Column('total_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_rate_code', sa.String(length=32), nullable=True),
    sa.Column('tax_breakdown', sa.JSON(), nullable=False),
    sa.Column('priced_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('priced_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('invoice_id', sa.Uuid(), nullable=True),
    sa.Column('voided_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('void_reason', sa.String(length=300), nullable=True),
    sa.CheckConstraint("status IN ('active', 'invoiced', 'void')", name='ck_shipment_charges_status'),
    sa.CheckConstraint('chargeable_weight_g >= actual_weight_g AND chargeable_weight_g >= volumetric_weight_g', name='ck_shipment_charges_chargeable'),
    sa.CheckConstraint('length(currency) = 3 AND currency = upper(currency)', name='ck_shipment_charges_currency'),
    sa.CheckConstraint('subtotal_minor >= 0 AND tax_minor >= 0 AND total_minor = subtotal_minor + tax_minor', name='ck_shipment_charges_totals'),
    sa.ForeignKeyConstraint(['organization_id', 'customer_id'], ['customers.organization_id', 'customers.id'], name='fk_shipment_charges_customer', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'invoice_id'], ['invoices.organization_id', 'invoices.id'], name='fk_shipment_charges_invoice', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'rate_card_id'], ['rate_cards.organization_id', 'rate_cards.id'], name='fk_shipment_charges_rate_card', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_shipment_charges_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['priced_by_user_id'], ['users.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_shipment_charges_org_id')
    )
    op.create_index('ix_shipment_charges_org_customer', 'shipment_charges', ['organization_id', 'customer_id', 'status'], unique=False)
    op.create_index('uq_shipment_charges_live', 'shipment_charges', ['shipment_id'], unique=True, postgresql_where=sa.text("status IN ('active', 'invoiced')"), sqlite_where=sa.text("status IN ('active', 'invoiced')"))
    op.create_table('invoice_lines',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('invoice_id', sa.Uuid(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('shipment_charge_id', sa.Uuid(), nullable=True),
    sa.Column('shipment_id', sa.Uuid(), nullable=True),
    sa.Column('service_type', sa.String(length=16), nullable=True),
    sa.Column('description', sa.String(length=300), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('unit_amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('amount_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_minor', sa.BigInteger(), nullable=False),
    sa.Column('total_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_rate_code', sa.String(length=32), nullable=True),
    sa.CheckConstraint('quantity > 0 AND amount_minor >= 0 AND tax_minor >= 0 AND total_minor = amount_minor + tax_minor', name='ck_invoice_lines_amounts'),
    sa.ForeignKeyConstraint(['organization_id', 'invoice_id'], ['invoices.organization_id', 'invoices.id'], name='fk_invoice_lines_invoice', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_charge_id'], ['shipment_charges.organization_id', 'shipment_charges.id'], name='fk_invoice_lines_charge', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'shipment_id'], ['shipments.organization_id', 'shipments.id'], name='fk_invoice_lines_shipment', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('invoice_id', 'sequence', name='uq_invoice_lines_sequence'),
    sa.UniqueConstraint('organization_id', 'id', name='uq_invoice_lines_org_id')
    )
    op.create_index('ix_invoice_lines_org_invoice', 'invoice_lines', ['organization_id', 'invoice_id'], unique=False)
    op.create_table('invoice_line_taxes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('invoice_line_id', sa.Uuid(), nullable=False),
    sa.Column('invoice_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=40), nullable=False),
    sa.Column('rate_bps', sa.Integer(), nullable=False),
    sa.Column('taxable_minor', sa.BigInteger(), nullable=False),
    sa.Column('tax_minor', sa.BigInteger(), nullable=False),
    sa.CheckConstraint('rate_bps BETWEEN 0 AND 10000 AND taxable_minor >= 0 AND tax_minor >= 0', name='ck_invoice_line_taxes_amounts'),
    sa.ForeignKeyConstraint(['organization_id', 'invoice_id'], ['invoices.organization_id', 'invoices.id'], name='fk_invoice_line_taxes_invoice', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'invoice_line_id'], ['invoice_lines.organization_id', 'invoice_lines.id'], name='fk_invoice_line_taxes_line', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    if op.get_bind().dialect.name == "postgresql":
        _triggers()


def _triggers() -> None:
    op.execute(INVOICE_GUARD)
    op.execute(INVOICE_CHILD_GUARD)
    op.execute("CREATE TRIGGER trg_invoices_guard BEFORE UPDATE OR DELETE ON invoices FOR EACH ROW "
               f"EXECUTE FUNCTION courier_invoice_guard({_args(INVOICE_MUTABLE)})")
    for table in ("invoice_lines", "invoice_line_taxes"):
        op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE INSERT OR UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION courier_invoice_child_guard()")
    for table, mutable in GUARDED.items():
        op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION courier_guard_immutable({_args(mutable)})")


def _refuse_if_data(tables: tuple[str, ...]) -> None:
    """Downgrading would DROP these tables; refuse while they hold business records (never silently lossy)."""
    bind = op.get_bind()          # migrations run as the table owner, which RLS does not restrict
    from sqlalchemy import text as _text
    populated = [t for t in tables if bind.execute(_text(f"SELECT EXISTS (SELECT 1 FROM {t})")).scalar()]
    if populated:
        raise RuntimeError("Refusing to downgrade: these tables still contain records and would be dropped: "
                           + ", ".join(populated) + ". Export/archive them first; nothing was changed.")


def downgrade() -> None:
    _refuse_if_data(('invoices', 'payments', 'credit_notes', 'refunds', 'payment_allocations', 'shipment_charges'))
    if op.get_bind().dialect.name == "postgresql":
        for table in ["invoices", "invoice_lines", "invoice_line_taxes", *GUARDED]:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}")
        op.execute("DROP FUNCTION IF EXISTS courier_invoice_child_guard()")
        op.execute("DROP FUNCTION IF EXISTS courier_invoice_guard()")
    op.drop_table('invoice_line_taxes')
    op.drop_index('ix_invoice_lines_org_invoice', table_name='invoice_lines')
    op.drop_table('invoice_lines')
    op.drop_index('uq_shipment_charges_live', table_name='shipment_charges', postgresql_where=sa.text("status IN ('active', 'invoiced')"), sqlite_where=sa.text("status IN ('active', 'invoiced')"))
    op.drop_index('ix_shipment_charges_org_customer', table_name='shipment_charges')
    op.drop_table('shipment_charges')
    op.drop_index('ix_refunds_org_refunded', table_name='refunds')
    op.drop_table('refunds')
    op.drop_index('ix_payment_allocations_org_payment', table_name='payment_allocations')
    op.drop_index('ix_payment_allocations_org_invoice', table_name='payment_allocations')
    op.drop_table('payment_allocations')
    op.drop_table('credit_notes')
    op.drop_table('tax_rate_components')
    op.drop_index('ix_rate_cards_lookup', table_name='rate_cards')
    op.drop_table('rate_cards')
    op.drop_index('ix_pricing_zone_rules_org_country', table_name='pricing_zone_rules')
    op.drop_table('pricing_zone_rules')
    op.drop_index('uq_payments_provider_reference', table_name='payments', postgresql_where=sa.text('provider_reference IS NOT NULL'), sqlite_where=sa.text('provider_reference IS NOT NULL'))
    op.drop_index('ix_payments_org_received', table_name='payments')
    op.drop_table('payments')
    op.drop_index('ix_invoices_org_status_due', table_name='invoices')
    op.drop_index('ix_invoices_org_customer', table_name='invoices')
    op.drop_table('invoices')
    op.drop_table('tax_rates')
    op.drop_table('pricing_zones')
    op.drop_table('document_sequences')
