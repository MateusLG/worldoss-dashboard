from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from worldoss.app import create_app
from worldoss.config import Settings
from worldoss.emails import Rendered, process_outbox
from worldoss.shipping import HAND, parse_cep_ranges

PASSWORD = "senha-de-teste-do-painel"
SETTINGS = Settings(
    database_url="sqlite://",
    site_dir=None,
    admin_password=PASSWORD,
    public_base_url="http://loja.exemplo",
)
ITEMS = [{"product": "jesus-saves-bro", "fit": "M", "size": "G", "qty": 1}]
DF = {
    "cep": "70040-010",
    "street": "SBS Quadra 2",
    "number": "1",
    "complement": "",
    "district": "Asa Sul",
    "city": "Brasília",
    "state": "DF",
}
CUSTOMER = {
    "name": "Ana Paula Lima",
    "email": "ana@example.com",
    "cpf": "123.456.789-09",
    "phone": "(61) 98189-9325",
}


class Box:
    def __init__(self) -> None:
        self.sent: list[Rendered] = []

    def send(self, to: str, r: Rendered) -> None:
        self.sent.append(r)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(SETTINGS)) as c:
        yield c


def test_cep_ranges() -> None:
    assert parse_cep_ranges("70000-000-72799-999, 73000000") == [
        (70000000, 72799999),
        (73000000, 73000000),
    ]


def test_hand_delivery_only_in_df(client: TestClient) -> None:
    df = client.post("/api/shipping/quote", json={"cep": "70040-010", "items": ITEMS}).json()
    first = df["options"][0]
    assert first["service_id"] == HAND
    assert first["name"] == "Entrega em mãos"
    assert first["price"] == "0.00"
    assert "WhatsApp" in first["note"]
    sp = client.post("/api/shipping/quote", json={"cep": "01310-100", "items": ITEMS}).json()
    assert HAND not in {o["service_id"] for o in sp["options"]}
    go = client.post("/api/shipping/quote", json={"cep": "73800-000", "items": ITEMS}).json()
    assert HAND not in {o["service_id"] for o in go["options"]}


def test_hand_delivery_disabled() -> None:
    s = SETTINGS.model_copy(update={"hand_delivery": False})
    with TestClient(create_app(s)) as c:
        r = c.post("/api/shipping/quote", json={"cep": "70040-010", "items": ITEMS}).json()
        assert HAND not in {o["service_id"] for o in r["options"]}


def test_hand_delivery_order_flow(client: TestClient) -> None:
    body: dict[str, Any] = {
        "items": ITEMS,
        "customer": CUSTOMER,
        "address": DF,
        "shipping_service_id": HAND,
        "payment": {"method": "pix"},
    }
    r = client.post("/api/orders", json=body)
    assert r.status_code == 201, r.text
    o = r.json()
    assert Decimal(o["shipping_cost"]) == 0
    assert Decimal(o["total"]) == Decimal("150.00")
    oid = o["id"]
    client.post(f"/api/fake/pay/{oid}")
    client.post("/api/admin/login", json={"password": PASSWORD})
    # sem rastreio, pode marcar como saiu para entrega
    r = client.patch(f"/api/admin/orders/{oid}", json={"fulfillment": "shipped"})
    assert r.status_code == 200, r.text
    assert r.json()["hand"] is True

    box = Box()
    app: Any = client.app
    process_outbox(app.state.sessions, box, SETTINGS)
    subjects = [m.subject for m in box.sent]
    assert any("vamos combinar a entrega" in s for s in subjects)
    paid = next(m for m in box.sent if m.subject.startswith("Pagamento confirmado"))
    assert "entrega em mãos" in paid.html
    assert "Correios" not in paid.html
