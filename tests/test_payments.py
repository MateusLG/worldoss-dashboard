import hashlib
import hmac
import json
from decimal import Decimal

import httpx
import pytest

from worldoss.payments import (
    Address,
    CardData,
    FakePayments,
    MercadoPagoPayments,
    Payer,
    PaymentItem,
    PaymentRequest,
    map_status,
    verify_webhook,
)

PAYER = Payer(
    name="João da Silva Souza", email="joao@example.com", cpf="12345678909", phone="61981899325"
)
ADDRESS = Address(
    cep="01310100",
    street="Av. Paulista",
    number="1000",
    complement="",
    district="Bela Vista",
    city="São Paulo",
    state="SP",
)


def request(method: str, card: CardData | None = None) -> PaymentRequest:
    return PaymentRequest(
        order_id="WO-ABC123",
        total=Decimal("325.00"),
        description="1x Rash Guard Jesus Saves Bro (Lote 01) + 1x Rash Guard Depois da Queda",
        method=method,
        payer=PAYER,
        address=ADDRESS,
        card=card,
        items=(
            PaymentItem(
                "jesus-saves-bro", "Rash Guard Jesus Saves Bro", "Masculino G", Decimal("150"), 1
            ),
            PaymentItem(
                "depois-da-queda", "Rash Guard Depois da Queda", "Feminino P", Decimal("150"), 1
            ),
        ),
    )


def capture() -> tuple[dict[str, object], httpx.MockTransport]:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["headers"] = dict(req.headers)
        seen["body"] = json.loads(req.content)
        method = seen["body"]["transactions"]["payments"][0]["payment_method"]["id"]  # type: ignore[index]
        pm: dict[str, object] = {"id": method}
        status, detail = "action_required", "waiting_transfer"
        if method == "pix":
            pm |= {"qr_code": "000201PIX", "qr_code_base64": "aW1n", "ticket_url": "https://mp/pix"}
        elif method == "boleto":
            pm |= {"ticket_url": "https://mp/boleto", "digitable_line": "2379000"}
            detail = "waiting_payment"
        else:
            status, detail = "processed", "accredited"
        return httpx.Response(
            201,
            json={
                "id": "ORD01TEST",
                "status": status,
                "status_detail": detail,
                "transactions": {
                    "payments": [{"id": "PAY01", "status": status, "payment_method": pm}]
                },
            },
        )

    return seen, httpx.MockTransport(handler)


def mp(transport: httpx.MockTransport) -> MercadoPagoPayments:
    return MercadoPagoPayments("APP_USR-token", "WORLDOSS", transport=transport)


async def test_pix_body_and_result() -> None:
    seen, transport = capture()
    result = await mp(transport).create(request("pix"))
    assert seen["url"] == "https://api.mercadopago.com/v1/orders"
    headers = seen["headers"]
    assert isinstance(headers, dict)
    assert headers["authorization"] == "Bearer APP_USR-token"
    assert headers["x-idempotency-key"] == "WO-ABC123-pix"
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["type"] == "online"
    assert body["processing_mode"] == "automatic"
    assert body["external_reference"] == "WO-ABC123"
    assert body["total_amount"] == "325.00"
    payment = body["transactions"]["payments"][0]
    assert payment["amount"] == "325.00"
    assert payment["payment_method"] == {"id": "pix", "type": "bank_transfer"}
    assert body["description"].startswith("1x Rash Guard Jesus Saves Bro")
    assert body["items"] == [
        {
            "external_code": "jesus-saves-bro",
            "title": "Rash Guard Jesus Saves Bro",
            "description": "Masculino G",
            "unit_price": "150.00",
            "quantity": 1,
        },
        {
            "external_code": "depois-da-queda",
            "title": "Rash Guard Depois da Queda",
            "description": "Feminino P",
            "unit_price": "150.00",
            "quantity": 1,
        },
    ]
    assert result.provider_id == "ORD01TEST"
    assert result.status == "awaiting_payment"
    assert result.pix_qr_code == "000201PIX"
    assert result.pix_qr_base64 == "aW1n"


async def test_boleto_requires_cpf_and_address() -> None:
    seen, transport = capture()
    result = await mp(transport).create(request("boleto"))
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["transactions"]["payments"][0]["payment_method"] == {
        "id": "boleto",
        "type": "ticket",
    }
    payer = body["payer"]
    assert payer["first_name"] == "João"
    assert payer["last_name"] == "da Silva Souza"
    assert payer["identification"] == {"type": "CPF", "number": "12345678909"}
    assert payer["address"]["zip_code"] == "01310100"
    assert payer["address"]["state"] == "SP"
    assert result.ticket_url == "https://mp/boleto"
    assert result.digitable_line == "2379000"


async def test_card_body_single_installment() -> None:
    seen, transport = capture()
    card = CardData(token="tok_123", payment_method_id="master", payment_type="credit_card")
    result = await mp(transport).create(request("card", card))
    body = seen["body"]
    assert isinstance(body, dict)
    pm = body["transactions"]["payments"][0]["payment_method"]
    assert pm == {
        "id": "master",
        "type": "credit_card",
        "token": "tok_123",
        "installments": 1,
        "statement_descriptor": "WORLDOSS",
    }
    assert body["capture_mode"] == "automatic"
    assert result.status == "paid"


def test_card_without_token_rejected() -> None:
    with pytest.raises(ValueError):
        request("card", None).require_card()


@pytest.mark.parametrize(
    ("mp_status", "ours"),
    [
        ("processed", "paid"),
        ("action_required", "awaiting_payment"),
        ("processing", "awaiting_payment"),
        ("failed", "failed"),
        ("canceled", "cancelled"),
        ("expired", "expired"),
    ],
)
def test_map_status(mp_status: str, ours: str) -> None:
    assert map_status(mp_status) == ours


async def test_fake_payments() -> None:
    fake = FakePayments()
    pix = await fake.create(request("pix"))
    assert pix.status == "awaiting_payment"
    assert pix.pix_qr_code
    card = await fake.create(
        request("card", CardData(token="x", payment_method_id="visa", payment_type="credit_card"))
    )
    assert card.status == "paid"


def sign(secret: str, data_id: str, request_id: str, ts: str) -> str:
    manifest = f"id:{data_id.lower()};request-id:{request_id};ts:{ts};"
    return hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()


def test_verify_webhook() -> None:
    v1 = sign("segredo", "ORD01TEST", "req-1", "1704908010")
    header = f"ts=1704908010,v1={v1}"
    assert verify_webhook(header, "req-1", "ORD01TEST", "segredo") is True
    assert verify_webhook(header, "req-1", "ORD01TEST", "outro") is False
    assert verify_webhook("lixo", "req-1", "ORD01TEST", "segredo") is False
