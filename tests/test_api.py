from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from worldoss.app import create_app
from worldoss.config import Settings
from worldoss.models import Coupon, Order

ITEMS = [{"product": "jesus-saves-bro", "fit": "M", "size": "G", "qty": 2}]
MIXED = [
    {"product": "jesus-saves-bro", "fit": "M", "size": "G", "qty": 2},
    {"product": "depois-da-queda", "fit": "F", "size": "P", "qty": 1},
]
CUSTOMER = {
    "name": "Ana Paula Lima",
    "email": "ana@example.com",
    "cpf": "123.456.789-09",
    "phone": "(61) 98189-9325",
}
ADDRESS = {
    "cep": "01310-100",
    "street": "Av. Paulista",
    "number": "1000",
    "complement": "",
    "district": "Bela Vista",
    "city": "São Paulo",
    "state": "SP",
}


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(Settings(database_url="sqlite://", site_dir=None))
    with app.state.sessions() as s:
        s.add_all(
            [
                Coupon(code="PERC10", kind="percent", value=Decimal("10")),
                Coupon(
                    code="VELHO",
                    kind="percent",
                    value=Decimal("10"),
                    expires_at=datetime.now(UTC) - timedelta(days=1),
                ),
                Coupon(code="UMAVEZ", kind="fixed", value=Decimal("20"), max_uses=1),
            ]
        )
        s.commit()
    with TestClient(app) as c:
        yield c


def order_payload(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "items": ITEMS,
        "customer": CUSTOMER,
        "address": ADDRESS,
        "shipping_service_id": 1,
        "payment": {"method": "pix"},
    }
    base.update(kw)
    return base


def test_config_exposes_public_data_only(client: TestClient) -> None:
    data = client.get("/api/config").json()
    assert data["payment_provider"] == "fake"
    assert "mp_access_token" not in data
    assert "price" not in data
    products = {p["slug"]: p for p in data["products"]}
    assert set(products) == {"jesus-saves-bro", "depois-da-queda"}
    queda = products["depois-da-queda"]
    assert queda["name"] == "Rash Guard Depois da Queda"
    assert queda["collection"] == "Depois da Queda"
    assert queda["batch"] == "Lote 01"
    assert queda["price"] == "150.00"
    assert queda["sizes"]["F"] == ["PP", "P", "M", "G", "GG"]
    assert queda["sizes"]["M"][-1] == "XG3"


def test_product_detail(client: TestClient) -> None:
    r = client.get("/api/products/jesus-saves-bro")
    assert r.status_code == 200
    assert r.json()["name"] == "Rash Guard Jesus Saves Bro"
    assert r.json()["price"] == "150.00"
    r = client.get("/api/products/nao-existe")
    assert r.status_code == 404


def test_shipping_quote(client: TestClient) -> None:
    r = client.post("/api/shipping/quote", json={"cep": "01310-100", "items": ITEMS})
    assert r.status_code == 200
    data = r.json()
    assert data["subtotal"] == "300.00"
    assert {o["name"] for o in data["options"]} == {"PAC", "SEDEX"}


def test_shipping_quote_mixed_cart(client: TestClient) -> None:
    r = client.post("/api/shipping/quote", json={"cep": "01310-100", "items": MIXED})
    assert r.status_code == 200
    assert r.json()["pieces"] == 3
    assert r.json()["subtotal"] == "450.00"


def test_unknown_product_rejected(client: TestClient) -> None:
    bad = [{"product": "nao-existe", "fit": "M", "size": "G", "qty": 1}]
    r = client.post("/api/shipping/quote", json={"cep": "01310-100", "items": bad})
    assert r.status_code == 422
    assert r.json()["detail"] == "Produto inexistente."
    r = client.post("/api/orders", json=order_payload(items=bad))
    assert r.status_code == 422


def test_shipping_quote_invalid_cep(client: TestClient) -> None:
    r = client.post("/api/shipping/quote", json={"cep": "123", "items": ITEMS})
    assert r.status_code == 422
    assert "CEP" in r.json()["detail"]


def test_coupon_validate(client: TestClient) -> None:
    r = client.post("/api/coupons/validate", json={"code": "perc10", "items": ITEMS})
    assert r.status_code == 200
    assert r.json()["discount"] == "30.00"
    r = client.post("/api/coupons/validate", json={"code": "VELHO", "items": ITEMS})
    assert r.status_code == 422
    assert "expirou" in r.json()["detail"]
    r = client.post("/api/coupons/validate", json={"code": "NAOEXISTE", "items": ITEMS})
    assert r.status_code == 422


def test_create_pix_order_ignores_tampered_values(client: TestClient) -> None:
    pac = next(
        o
        for o in client.post(
            "/api/shipping/quote", json={"cep": "01310100", "items": ITEMS}
        ).json()["options"]
        if o["service_id"] == 1
    )
    payload = order_payload(
        coupon="PERC10", total="1.00", unit_price="0.01", shipping_cost="0.00", discount="300.00"
    )
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["status"] == "awaiting_payment"
    assert order["subtotal"] == "300.00"
    assert order["discount"] == "30.00"
    assert order["shipping_cost"] == pac["price"]
    expected = Decimal("270.00") + Decimal(pac["price"])
    assert Decimal(order["total"]) == expected
    assert order["payment"]["pix_qr_code"]
    assert "cpf" not in order.get("customer", {})

    again = client.get(f"/api/orders/{order['id']}").json()
    assert again["total"] == order["total"]


def test_mixed_order_lists_products(client: TestClient) -> None:
    r = client.post("/api/orders", json=order_payload(items=MIXED, coupon="PERC10"))
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["subtotal"] == "450.00"
    assert order["discount"] == "45.00"
    assert "unit_price" not in order
    assert [
        (i["name"], i["fit"], i["size"], i["qty"], i["unit_price"]) for i in order["items"]
    ] == [
        ("Rash Guard Jesus Saves Bro", "M", "G", 2, "150.00"),
        ("Rash Guard Depois da Queda", "F", "P", 1, "150.00"),
    ]
    again = client.get(f"/api/orders/{order['id']}").json()
    assert again["items"] == order["items"]


def test_invalid_cpf_rejected(client: TestClient) -> None:
    bad = {**CUSTOMER, "cpf": "111.111.111-11"}
    r = client.post("/api/orders", json=order_payload(customer=bad))
    assert r.status_code == 422
    assert "CPF" in r.json()["detail"]


def test_unknown_shipping_service_conflict(client: TestClient) -> None:
    r = client.post("/api/orders", json=order_payload(shipping_service_id=99))
    assert r.status_code == 409


def test_invalid_coupon_on_order(client: TestClient) -> None:
    r = client.post("/api/orders", json=order_payload(coupon="VELHO"))
    assert r.status_code == 422


def test_card_order_paid_immediately_counts_coupon(client: TestClient) -> None:
    pay = {"method": "card", "card_token": "tok", "payment_method_id": "visa"}
    r = client.post("/api/orders", json=order_payload(coupon="UMAVEZ", payment=pay))
    assert r.status_code == 201
    assert r.json()["status"] == "paid"
    r2 = client.post("/api/orders", json=order_payload(coupon="UMAVEZ", payment=pay))
    assert r2.status_code == 422
    assert "esgotado" in r2.json()["detail"]


def test_card_without_token(client: TestClient) -> None:
    r = client.post("/api/orders", json=order_payload(payment={"method": "card"}))
    assert r.status_code == 422


def test_fake_pay_marks_paid_and_counts_coupon_once(client: TestClient) -> None:
    oid = client.post("/api/orders", json=order_payload(coupon="UMAVEZ")).json()["id"]
    assert client.post(f"/api/fake/pay/{oid}").json()["status"] == "paid"
    assert client.post(f"/api/fake/pay/{oid}").json()["status"] == "paid"
    app = client.app
    with app.state.sessions() as s:  # type: ignore[attr-defined]
        assert s.get(Coupon, "UMAVEZ").uses == 1
        assert s.get(Order, oid).coupon_counted is True


def test_order_not_found(client: TestClient) -> None:
    assert client.get("/api/orders/WO-NOPE").status_code == 404


def test_webhook_rejects_bad_signature() -> None:
    app = create_app(
        Settings(
            database_url="sqlite://",
            payment_provider="mercadopago",
            mp_access_token="x",
            mp_webhook_secret="segredo",
        )
    )
    with TestClient(app) as c:
        r = c.post(
            "/api/webhooks/mercadopago?data.id=ORD1&type=order",
            headers={"x-signature": "ts=1,v1=abc", "x-request-id": "r"},
            json={"type": "order", "data": {"id": "ORD1"}},
        )
        assert r.status_code == 401
