"""Monthly bill from the admin-managed plan rows."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from subscriptions.models import Plan


def monthly_fee_cents(plan: Plan, paid_consultations: int) -> int:
    """The month's subscription fee for a number of fully paid consultations (VAT excluded)."""
    if plan.is_custom_quote:
        raise ValueError("This plan is priced by quote.")
    if paid_consultations < 0:
        raise ValueError("Consultations cannot be negative.")
    bands = list(plan.bands.order_by("up_to_consultations"))
    if not bands:
        raise ValueError(f"Plan {plan.code} has no price bands.")
    fee: int | None = None
    for band in bands:
        if paid_consultations <= band.up_to_consultations:
            fee = band.price_cents
            break
    if fee is None:
        last = bands[-1]
        fee = last.price_cents + (paid_consultations - last.up_to_consultations) * plan.extra_consultation_cents
    if plan.monthly_cap_cents is not None:
        fee = min(fee, plan.monthly_cap_cents)
    return fee


def with_vat_cents(plan: Plan, amount_cents: int) -> int:
    vat = (Decimal(amount_cents) * plan.vat_rate_percent / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return amount_cents + int(vat)
