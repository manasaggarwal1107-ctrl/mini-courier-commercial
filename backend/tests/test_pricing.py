"""Unit tests for the pure pricing / tax calculator (app.domain.pricing)."""
import pytest

from app.domain.pricing import (ParcelInput, PricingError, RateCardInput, TaxComponent, allocate_tax_share, price,
                                round_half_up, taxes, volumetric_weight_g, weights)


def test_volumetric_weight_formula_matches_cm_definition():
    # 50 x 40 x 30 cm = 60,000 cm3 / 5000 = 12 kg = 12,000 g
    assert volumetric_weight_g(ParcelInput(1000, 500, 400, 300), 5000) == 12_000
    # Divisor 6000 -> 10 kg
    assert volumetric_weight_g(ParcelInput(1000, 500, 400, 300), 6000) == 10_000
    # Rounds UP to the next gram: 10 x 10 x 10 cm = 1000 cm3 / 6000 = 0.1667 kg -> 167 g
    assert volumetric_weight_g(ParcelInput(1000, 100, 100, 100), 6000) == 167
    assert volumetric_weight_g(ParcelInput(1000), 5000) == 0  # no dimensions


def test_chargeable_weight_is_per_parcel_maximum():
    parcels = [ParcelInput(20_000, 500, 400, 300),   # actual 20 kg > volumetric 12 kg
               ParcelInput(2_000, 600, 500, 400)]    # volumetric 24 kg > actual 2 kg
    w = weights(parcels, 5000)
    assert (w.actual_g, w.volumetric_g, w.chargeable_g) == (22_000, 36_000, 44_000)


def test_price_components_and_minimum_charge():
    card = RateCardInput(base_fee_minor=5000, included_weight_g=500, weight_step_g=500, per_step_minor=2000,
                         per_parcel_minor=500, fragile_surcharge_minor=1500, insurance_bps=100, min_charge_minor=0)
    q = price(card, [ParcelInput(2500, fragile=True)], declared_value_minor=100_000)
    by = {line["code"]: line["amount_minor"] for line in q.lines}
    # 2.5 kg - 0.5 kg included = 2.0 kg -> 4 steps of 500 g x 20.00
    assert by == {"base": 5000, "weight": 8000, "parcels": 500, "fragile": 1500, "insurance": 1000}
    assert q.subtotal_minor == 16_000
    small = price(RateCardInput(base_fee_minor=1000, min_charge_minor=4000), [ParcelInput(100)])
    assert small.subtotal_minor == 4000 and small.lines[-1]["code"] == "minimum"


def test_partial_weight_step_rounds_up():
    card = RateCardInput(weight_step_g=500, per_step_minor=1000)
    assert price(card, [ParcelInput(501)]).subtotal_minor == 2000
    assert price(card, [ParcelInput(500)]).subtotal_minor == 1000


def test_distance_pricing_requires_distance():
    card = RateCardInput(per_km_minor=1200)
    assert price(card, [ParcelInput(1000)], distance_m=12_100).subtotal_minor == 13 * 1200
    with pytest.raises(PricingError) as err:
        price(card, [ParcelInput(1000)])
    assert err.value.code == "distance_unavailable"
    with pytest.raises(PricingError):
        price(card, [])


def test_tax_components_round_half_up_separately():
    split = taxes(10_005, [TaxComponent("CGST", 900), TaxComponent("SGST", 900)])
    assert [t["tax_minor"] for t in split] == [900, 900]          # 900.45 -> 900 each
    assert taxes(10_005, [TaxComponent("IGST", 1800)])[0]["tax_minor"] == 1801  # 1800.9 -> 1801
    assert round_half_up(5, 10) == 1 and round_half_up(4, 10) == 0


def test_credit_note_tax_share_is_proportional():
    assert allocate_tax_share(11_800, 11_800, 1_800) == (10_000, 1_800)
    sub, tax = allocate_tax_share(5_000, 11_800, 1_800)
    assert sub + tax == 5_000 and tax == 763
