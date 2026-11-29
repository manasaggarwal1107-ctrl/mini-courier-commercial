"""Pure pricing and tax calculations (Phase 09). Integer minor units only; no floats.

Volumetric weight
-----------------
Industry convention: volumetric kg = L(cm) x W(cm) x H(cm) / D, where the divisor
D is configured per rate card in cm^3 per kg (5000 is common for express, 6000
for economy). With dimensions stored in millimetres:

    L_cm * W_cm * H_cm / D  kg  =  (L_mm * W_mm * H_mm / 1000) / D  kg
                               =   L_mm * W_mm * H_mm / D           grams

so ``volumetric_g = ceil(L_mm * W_mm * H_mm / D)``. Parcels without dimensions
contribute volumetric weight 0 (actual weight still applies).

Chargeable weight = sum over parcels of max(actual_g, volumetric_g).

Price
-----
    weight_charge = ceil(max(0, chargeable - included) / step) * per_step
    distance      = ceil(distance_m / 1000) * per_km      (only when per_km is set)
    insurance     = round_half_up(declared_value * insurance_bps / 10000)
    subtotal      = max(min_charge, base + weight + parcels*per_parcel + distance
                                     + fragile_parcels*fragile_surcharge + insurance)

Tax: each component is round_half_up(taxable * rate_bps / 10000) computed on the
line subtotal, so CGST 9% + SGST 9% may differ by one minor unit from IGST 18% -
exactly as separately stated components require. No tax treatment is hard-coded;
whether a component applies is configuration (tax rates). This is not tax advice.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Sequence


def round_half_up(numerator: int, denominator: int) -> int:
    return int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)


@dataclass(frozen=True)
class ParcelInput:
    weight_g: int
    length_mm: Optional[int] = None
    width_mm: Optional[int] = None
    height_mm: Optional[int] = None
    fragile: bool = False


@dataclass(frozen=True)
class RateCardInput:
    base_fee_minor: int = 0
    included_weight_g: int = 0
    weight_step_g: int = 500
    per_step_minor: int = 0
    per_parcel_minor: int = 0
    per_km_minor: Optional[int] = None
    volumetric_divisor: int = 5000
    min_charge_minor: int = 0
    fragile_surcharge_minor: int = 0
    insurance_bps: int = 0


@dataclass(frozen=True)
class TaxComponent:
    name: str
    rate_bps: int


def volumetric_weight_g(p: ParcelInput, divisor: int) -> int:
    if not (p.length_mm and p.width_mm and p.height_mm):
        return 0
    return ceil_div(p.length_mm * p.width_mm * p.height_mm, divisor)


@dataclass(frozen=True)
class Weights:
    actual_g: int
    volumetric_g: int
    chargeable_g: int


def weights(parcels: Sequence[ParcelInput], divisor: int) -> Weights:
    actual = sum(p.weight_g for p in parcels)
    vol = [volumetric_weight_g(p, divisor) for p in parcels]
    return Weights(actual, sum(vol), sum(max(p.weight_g, v) for p, v in zip(parcels, vol)))


class PricingError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Quote:
    weights: Weights
    lines: list[dict]
    subtotal_minor: int
    distance_m: Optional[int]


def price(card: RateCardInput, parcels: Sequence[ParcelInput], *, declared_value_minor: Optional[int] = None,
          distance_m: Optional[int] = None) -> Quote:
    if not parcels:
        raise PricingError("no_parcels", "A shipment needs at least one parcel to be priced")
    w = weights(parcels, card.volumetric_divisor)
    lines: list[dict] = []

    def add(code: str, label: str, amount: int) -> None:
        if amount:
            lines.append({"code": code, "label": label, "amount_minor": amount})

    add("base", "Base fee", card.base_fee_minor)
    extra = max(0, w.chargeable_g - card.included_weight_g)
    steps = ceil_div(extra, card.weight_step_g) if extra else 0
    add("weight", f"Weight: {steps} x {card.weight_step_g} g above {card.included_weight_g} g", steps * card.per_step_minor)
    add("parcels", f"Parcel handling x {len(parcels)}", len(parcels) * card.per_parcel_minor)
    if card.per_km_minor is not None:
        if distance_m is None:
            raise PricingError("distance_unavailable",
                               "This rate card charges by distance but the addresses have no coordinates")
        km = ceil_div(distance_m, 1000)
        add("distance", f"Distance: {km} km (estimated)", km * card.per_km_minor)
    fragile = sum(1 for p in parcels if p.fragile)
    add("fragile", f"Fragile handling x {fragile}", fragile * card.fragile_surcharge_minor)
    if card.insurance_bps and declared_value_minor:
        add("insurance", f"Insurance {card.insurance_bps / 100:g}% of declared value",
            round_half_up(declared_value_minor * card.insurance_bps, 10_000))
    subtotal = sum(line["amount_minor"] for line in lines)
    if subtotal < card.min_charge_minor:
        add("minimum", "Minimum charge adjustment", card.min_charge_minor - subtotal)
        subtotal = card.min_charge_minor
    return Quote(w, lines, subtotal, distance_m if card.per_km_minor is not None else None)


def taxes(taxable_minor: int, components: Sequence[TaxComponent]) -> list[dict]:
    return [{"name": c.name, "rate_bps": c.rate_bps, "taxable_minor": taxable_minor,
             "tax_minor": round_half_up(taxable_minor * c.rate_bps, 10_000)} for c in components]


def allocate_tax_share(credit_total: int, invoice_total: int, invoice_tax: int) -> tuple[int, int]:
    """Split a gross credit amount into (subtotal, tax) proportionally to the invoice."""
    if invoice_total <= 0:
        return credit_total, 0
    tax = round_half_up(credit_total * invoice_tax, invoice_total)
    return credit_total - tax, tax
