from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from worldoss.catalog import CartItem, items_subtotal
from worldoss.models import Coupon
from worldoss.pricing import CouponError, compute_totals

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
PRICE = Decimal("150.00")


def coupon(**kw: object) -> Coupon:
    base: dict[str, object] = {
        "code": "X",
        "kind": "percent",
        "value": Decimal("10"),
        "min_subtotal": Decimal("0"),
        "max_uses": None,
        "uses": 0,
        "expires_at": None,
        "active": True,
    }
    base.update(kw)
    return Coupon(**base)


def test_totals_without_coupon() -> None:
    t = compute_totals(PRICE * 2, Decimal("25.00"), None, NOW)
    assert (t.subtotal, t.discount, t.shipping, t.total) == (
        Decimal("300.00"),
        Decimal("0.00"),
        Decimal("25.00"),
        Decimal("325.00"),
    )


def test_percent_coupon() -> None:
    t = compute_totals(PRICE * 2, Decimal("25.00"), coupon(code="PERC10"), NOW)
    assert t.discount == Decimal("30.00")
    assert t.total == Decimal("295.00")


def test_fixed_coupon_below_minimum() -> None:
    c = coupon(kind="fixed", value=Decimal("50"), min_subtotal=Decimal("200"))
    with pytest.raises(CouponError, match="mínimo"):
        compute_totals(PRICE * 1, Decimal("25.00"), c, NOW)


def test_fixed_coupon_never_exceeds_subtotal() -> None:
    c = coupon(kind="fixed", value=Decimal("999"))
    t = compute_totals(PRICE * 1, Decimal("20.00"), c, NOW)
    assert t.discount == Decimal("150.00")
    assert t.total == Decimal("20.00")


def test_free_shipping_coupon() -> None:
    t = compute_totals(
        PRICE * 1, Decimal("31.40"), coupon(kind="free_shipping", value=Decimal("0")), NOW
    )
    assert t.shipping == Decimal("0.00")
    assert t.discount == Decimal("0.00")
    assert t.total == Decimal("150.00")


@pytest.mark.parametrize(
    ("kw", "msg"),
    [
        ({"active": False}, "inválido"),
        ({"expires_at": NOW - timedelta(seconds=1)}, "expirou"),
        ({"max_uses": 5, "uses": 5}, "esgotado"),
    ],
)
def test_unusable_coupons(kw: dict[str, object], msg: str) -> None:
    with pytest.raises(CouponError, match=msg):
        compute_totals(PRICE * 1, Decimal("20.00"), coupon(**kw), NOW)


def test_naive_expiry_compared_as_utc() -> None:
    c = coupon(expires_at=datetime(2026, 11, 23))
    assert compute_totals(PRICE * 1, Decimal("0"), c, NOW).discount == Decimal("15.00")


def test_subtotal_two_products_with_percent_coupon() -> None:
    items = [
        CartItem(product="jesus-saves-bro", fit="M", size="G", qty=2),
        CartItem(product="depois-da-queda", fit="F", size="P", qty=1),
    ]
    subtotal = items_subtotal(items)
    assert subtotal == Decimal("450.00")
    t = compute_totals(subtotal, Decimal("25.00"), coupon(code="PERC10"), NOW)
    assert t.subtotal == Decimal("450.00")
    assert t.discount == Decimal("45.00")
    assert t.total == Decimal("430.00")
