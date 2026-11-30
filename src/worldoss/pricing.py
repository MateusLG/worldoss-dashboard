from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from worldoss.models import Coupon
from worldoss.money import brl, money


class CouponError(ValueError):
    pass


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    discount: Decimal
    shipping: Decimal
    total: Decimal


def check_coupon(coupon: Coupon, subtotal: Decimal, now: datetime) -> None:
    if not coupon.active:
        raise CouponError("Cupom inválido.")
    expires = coupon.expires_at
    # SQLite devolve datetime sem fuso; tudo é gravado em UTC.
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    starts = coupon.starts_at
    if starts is not None and starts.tzinfo is None:
        starts = starts.replace(tzinfo=UTC)
    if starts is not None and starts > now:
        raise CouponError("Este cupom ainda não está valendo.")
    if expires is not None and expires <= now:
        raise CouponError("Este cupom expirou.")
    if coupon.max_uses is not None and coupon.uses >= coupon.max_uses:
        raise CouponError("Este cupom está esgotado.")
    if subtotal < coupon.min_subtotal:
        raise CouponError(f"Valor mínimo para este cupom: {brl(coupon.min_subtotal)} em produtos.")


def compute_totals(
    items_subtotal: Decimal,
    shipping_cost: Decimal,
    coupon: Coupon | None,
    now: datetime,
) -> Totals:
    subtotal = money(items_subtotal)
    shipping = money(shipping_cost)
    discount = Decimal("0.00")
    if coupon is not None:
        check_coupon(coupon, subtotal, now)
        if coupon.kind == "percent":
            discount = money(subtotal * coupon.value / 100)
        elif coupon.kind == "fixed":
            discount = money(coupon.value)
        elif coupon.kind == "free_shipping":
            shipping = Decimal("0.00")
        discount = min(discount, subtotal)
    return Totals(subtotal, discount, shipping, money(subtotal - discount + shipping))
