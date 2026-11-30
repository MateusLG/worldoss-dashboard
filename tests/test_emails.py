from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from worldoss.app import create_app
from worldoss.config import Settings
from worldoss.emails import Rendered, process_outbox, render
from worldoss.models import EmailMessage, Order

PASSWORD = "senha-de-teste-do-painel"
SETTINGS = Settings(
    database_url="sqlite://",
    site_dir=None,
    admin_password=PASSWORD,
    public_base_url="http://loja.exemplo",
)
ITEMS = [{"product": "depois-da-queda", "fit": "F", "size": "P", "qty": 1}]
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
    "complement": "ap 12",
    "district": "Bela Vista",
    "city": "São Paulo",
    "state": "SP",
}


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Rendered]] = []
        self.fail = False

    def send(self, to: str, r: Rendered) -> None:
        if self.fail:
            raise OSError("smtp fora do ar")
        self.sent.append((to, r))


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(SETTINGS)) as c:
        c.post("/api/admin/login", json={"password": PASSWORD})
        yield c


def place(c: TestClient, method: str = "pix") -> str:
    body: dict[str, Any] = {
        "items": ITEMS,
        "customer": CUSTOMER,
        "address": ADDRESS,
        "shipping_service_id": 1,
        "payment": {"method": method},
    }
    r = c.post("/api/orders", json=body)
    assert r.status_code == 201, r.text
    oid: str = r.json()["id"]
    return oid


def flush(c: TestClient, box: Outbox) -> int:
    app: Any = c.app
    return process_outbox(app.state.sessions, box, SETTINGS)


def kinds(c: TestClient, oid: str) -> list[tuple[str, str]]:
    app: Any = c.app
    with app.state.sessions() as db:
        rows = db.scalars(select(EmailMessage).where(EmailMessage.order_id == oid))
        return [(m.kind, m.status) for m in rows]


def test_pix_order_journey(client: TestClient) -> None:
    box = Outbox()
    oid = place(client)
    assert flush(client, box) == 1
    to, r = box.sent[-1]
    assert to == "ana@example.com"
    assert "falta o Pix" in r.subject
    assert "FAKEPIX" in r.html or "Pix copia e cola" in r.html
    assert f"http://loja.exemplo/pedido.html?id={oid}" in r.text

    client.post(f"/api/fake/pay/{oid}")
    assert flush(client, box) == 1
    assert box.sent[-1][1].subject == f"Pagamento confirmado · pedido {oid}"
    assert "Av. Paulista" in box.sent[-1][1].html

    # Enviado exige rastreio
    r2 = client.patch(f"/api/admin/orders/{oid}", json={"fulfillment": "shipped"})
    assert r2.status_code == 422
    client.patch(
        f"/api/admin/orders/{oid}", json={"fulfillment": "shipped", "tracking_code": "qb1br"}
    )
    assert flush(client, box) == 1
    assert "QB1BR" in box.sent[-1][1].subject
    assert "rastreamento.correios.com.br" in box.sent[-1][1].html

    client.patch(f"/api/admin/orders/{oid}", json={"fulfillment": "delivered"})
    assert flush(client, box) == 1
    delivered = box.sent[-1][1]
    assert "7 dias" in delivered.html and "art. 49" in delivered.html
    # acompanhamento fica agendado para depois
    assert ("followup", "queued") in kinds(client, oid)

    # mudar de novo não duplica
    client.patch(f"/api/admin/orders/{oid}", json={"fulfillment": "shipped"})
    client.patch(f"/api/admin/orders/{oid}", json={"fulfillment": "delivered"})
    assert flush(client, box) == 0


def test_followup_sends_when_due(client: TestClient) -> None:
    box = Outbox()
    oid = place(client)
    client.post(f"/api/fake/pay/{oid}")
    client.patch(
        f"/api/admin/orders/{oid}", json={"fulfillment": "delivered", "tracking_code": "X1"}
    )
    flush(client, box)
    app: Any = client.app
    with app.state.sessions() as db:
        m = db.scalars(select(EmailMessage).where(EmailMessage.kind == "followup")).one()
        m.send_after = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    assert flush(client, box) == 1
    assert box.sent[-1][1].subject == "O tamanho ficou certo?"


def test_stale_email_is_skipped(client: TestClient) -> None:
    box = Outbox()
    oid = place(client)
    client.post(f"/api/fake/pay/{oid}")  # pagou antes do "falta o Pix" sair
    assert flush(client, box) == 1
    assert box.sent[0][1].subject.startswith("Pagamento confirmado")
    assert ("received", "skipped") in kinds(client, oid)


def test_expired_pix_email(client: TestClient) -> None:
    box = Outbox()
    oid = place(client)
    flush(client, box)
    app: Any = client.app
    with app.state.sessions() as db:
        o = db.get(Order, oid)
        assert o is not None
        from worldoss.emails import on_status_change

        o.status = "expired"
        on_status_change(db, o, "awaiting_payment")
        db.commit()
    assert flush(client, box) == 1
    assert "venceu" in box.sent[-1][1].subject


def test_manual_cancel_sends_nothing(client: TestClient) -> None:
    box = Outbox()
    oid = place(client)
    flush(client, box)
    client.patch(f"/api/admin/orders/{oid}", json={"cancel": True})
    assert flush(client, box) == 0


def test_retry_then_fail(client: TestClient) -> None:
    box = Outbox()
    box.fail = True
    oid = place(client)
    assert flush(client, box) == 0
    app: Any = client.app
    with app.state.sessions() as db:
        m = db.scalars(select(EmailMessage).where(EmailMessage.order_id == oid)).one()
        assert m.status == "queued"
        assert m.attempts == 1
        assert m.error == "smtp fora do ar"
        m.attempts = 4
        m.send_after = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    flush(client, box)
    assert kinds(client, oid) == [("received", "failed")]


def test_admin_history_preview_resend(client: TestClient) -> None:
    box = Outbox()
    oid = place(client)
    client.post(f"/api/fake/pay/{oid}")
    flush(client, box)
    data = client.get(f"/api/admin/orders/{oid}").json()
    emails = {e["kind"]: e for e in data["emails"]}
    assert emails["paid"]["status"] == "sent"
    assert emails["paid"]["label"] == "Pagamento confirmado"
    prev = client.get(f"/api/admin/emails/{emails['paid']['id']}/preview")
    assert prev.status_code == 200
    assert "Pagamento confirmado" in prev.text
    r = client.post(f"/api/admin/emails/{emails['paid']['id']}/resend")
    assert r.status_code == 200
    assert r.json()["copy"] == 1
    assert flush(client, box) == 1
    dash = client.get("/api/admin/dashboard?days=7").json()
    assert dash["emails"]["sent"] == 2
    assert dash["emails"]["provider"] == "console"


def test_public_order_shows_tracking(client: TestClient) -> None:
    oid = place(client)
    client.post(f"/api/fake/pay/{oid}")
    client.patch(
        f"/api/admin/orders/{oid}", json={"fulfillment": "shipped", "tracking_code": "AA1BR"}
    )
    pub = client.get(f"/api/orders/{oid}").json()
    assert pub["fulfillment"] == "shipped"
    assert pub["tracking_code"] == "AA1BR"
    assert "email" not in str(pub["customer"])


def test_templates_escape_customer_input() -> None:
    o = Order(
        id="WO-TESTE001",
        status="paid",
        items=[
            {
                "product": "jesus-saves-bro",
                "name": "Rash Guard Jesus Saves Bro",
                "fit": "M",
                "size": "G",
                "qty": 1,
                "unit_price": "150.00",
            }
        ],
        subtotal=150,
        discount=0,
        shipping_cost=20,
        total=170,
        shipping_service={"name": "PAC", "days": 6},
        coupon_code=None,
        customer={"name": "<script>x</script> Lima", "email": "a@b.c"},
        address={**ADDRESS, "street": "<b>Rua</b>"},
        payment_method="pix",
        payment_data={},
        fulfillment="pending",
    )
    for kind in ("paid", "shipped", "delivered", "followup"):
        r = render(kind, o, SETTINGS)
        assert "<script>" not in r.html
        assert "&lt;b&gt;Rua" in r.html or kind not in ("paid", "shipped")
