import hashlib
import hmac
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx

from worldoss.config import Settings
from worldoss.money import money

Method = Literal["pix", "boleto", "card"]

STATUS_MAP = {
    "processed": "paid",
    "action_required": "awaiting_payment",
    "processing": "awaiting_payment",
    "created": "awaiting_payment",
    "failed": "failed",
    "canceled": "cancelled",
    "cancelled": "cancelled",
    "expired": "expired",
    "refunded": "cancelled",
    "charged_back": "cancelled",
}


def map_status(provider_status: str) -> str:
    return STATUS_MAP.get(provider_status, "awaiting_payment")


@dataclass(frozen=True)
class Payer:
    name: str
    email: str
    cpf: str
    phone: str


@dataclass(frozen=True)
class Address:
    cep: str
    street: str
    number: str
    complement: str
    district: str
    city: str
    state: str


@dataclass(frozen=True)
class CardData:
    token: str
    payment_method_id: str
    payment_type: str = "credit_card"


@dataclass(frozen=True)
class PaymentItem:
    code: str
    title: str
    description: str
    unit_price: Decimal
    quantity: int


@dataclass(frozen=True)
class PaymentRequest:
    order_id: str
    total: Decimal
    description: str
    method: str
    payer: Payer
    address: Address
    card: CardData | None = None
    items: tuple[PaymentItem, ...] = ()

    def require_card(self) -> CardData:
        if self.card is None or not self.card.token:
            raise ValueError("Dados do cartão ausentes.")
        return self.card


@dataclass(frozen=True)
class PaymentResult:
    provider_id: str
    status: str
    status_detail: str = ""
    pix_qr_code: str | None = None
    pix_qr_base64: str | None = None
    ticket_url: str | None = None
    digitable_line: str | None = None

    def public_data(self) -> dict[str, Any]:
        return {
            "status_detail": self.status_detail,
            "pix_qr_code": self.pix_qr_code,
            "pix_qr_base64": self.pix_qr_base64,
            "ticket_url": self.ticket_url,
            "digitable_line": self.digitable_line,
        }


class PaymentProvider(Protocol):
    async def create(self, req: PaymentRequest) -> PaymentResult: ...

    async def fetch_status(self, provider_id: str) -> str: ...


class FakePayments:
    """Simulação local: Pix e boleto ficam aguardando; cartão aprova na hora."""

    async def create(self, req: PaymentRequest) -> PaymentResult:
        pid = "FAKE-" + secrets.token_hex(6).upper()
        if req.method == "card":
            req.require_card()
            return PaymentResult(pid, "paid", "accredited")
        if req.method == "pix":
            code = f"00020126SIMULACAO-PIX-{req.order_id}-{money(req.total)}5204000053039865802BR"
            return PaymentResult(pid, "awaiting_payment", "waiting_transfer", pix_qr_code=code)
        return PaymentResult(
            pid,
            "awaiting_payment",
            "waiting_payment",
            ticket_url=None,
            digitable_line="34191.79001 01043.510047 91020.150008 0 00000000000000",
        )

    async def fetch_status(self, provider_id: str) -> str:
        return "awaiting_payment"


class MercadoPagoPayments:
    BASE_URL = "https://api.mercadopago.com"

    def __init__(
        self,
        access_token: str,
        statement_descriptor: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        self.statement_descriptor = statement_descriptor
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.BASE_URL, headers=self.headers, transport=self.transport, timeout=20
        )

    def _payer(self, req: PaymentRequest) -> dict[str, Any]:
        first, _, last = req.payer.name.strip().partition(" ")
        a = req.address
        return {
            "email": req.payer.email,
            "entity_type": "individual",
            "first_name": first,
            "last_name": last or first,
            "identification": {"type": "CPF", "number": req.payer.cpf},
            "address": {
                "zip_code": a.cep,
                "street_name": a.street,
                "street_number": a.number or "S/N",
                "neighborhood": a.district,
                "city": a.city,
                "state": a.state,
            },
        }

    def _payment_method(self, req: PaymentRequest) -> dict[str, Any]:
        if req.method == "pix":
            return {"id": "pix", "type": "bank_transfer"}
        if req.method == "boleto":
            return {"id": "boleto", "type": "ticket"}
        card = req.require_card()
        return {
            "id": card.payment_method_id,
            "type": card.payment_type,
            "token": card.token,
            "installments": 1,
            "statement_descriptor": self.statement_descriptor,
        }

    def build_body(self, req: PaymentRequest) -> dict[str, Any]:
        amount = f"{money(req.total):.2f}"
        payment: dict[str, Any] = {"amount": amount, "payment_method": self._payment_method(req)}
        if req.method == "boleto":
            payment["expiration_time"] = "P3D"
        body: dict[str, Any] = {
            "type": "online",
            "processing_mode": "automatic",
            "external_reference": req.order_id,
            "description": req.description,
            "total_amount": amount,
            "payer": self._payer(req),
            "transactions": {"payments": [payment]},
        }
        if req.items:
            body["items"] = [
                {
                    "external_code": i.code,
                    "title": i.title,
                    "description": i.description,
                    "unit_price": f"{money(i.unit_price):.2f}",
                    "quantity": i.quantity,
                }
                for i in req.items
            ]
        if req.method == "card":
            body["capture_mode"] = "automatic"
        return body

    async def create(self, req: PaymentRequest) -> PaymentResult:
        headers = {"X-Idempotency-Key": f"{req.order_id}-{req.method}"}
        async with self._client() as client:
            resp = await client.post("/v1/orders", json=self.build_body(req), headers=headers)
        resp.raise_for_status()
        data = resp.json()
        payment = data.get("transactions", {}).get("payments", [{}])[0]
        pm = payment.get("payment_method", {})
        return PaymentResult(
            provider_id=str(data["id"]),
            status=map_status(str(data.get("status", ""))),
            status_detail=str(data.get("status_detail", "")),
            pix_qr_code=pm.get("qr_code"),
            pix_qr_base64=pm.get("qr_code_base64"),
            ticket_url=pm.get("ticket_url"),
            digitable_line=pm.get("digitable_line"),
        )

    async def fetch_status(self, provider_id: str) -> str:
        async with self._client() as client:
            resp = await client.get(f"/v1/orders/{provider_id}")
        resp.raise_for_status()
        return map_status(str(resp.json().get("status", "")))


def verify_webhook(x_signature: str, x_request_id: str, data_id: str, secret: str) -> bool:
    parts = dict(p.split("=", 1) for p in x_signature.split(",") if "=" in p)
    ts, v1 = parts.get("ts", "").strip(), parts.get("v1", "").strip()
    if not ts or not v1 or not secret:
        return False
    manifest = f"id:{data_id.lower()};request-id:{x_request_id};ts:{ts};"
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, v1)


def get_payment_provider(settings: Settings) -> PaymentProvider:
    if settings.payment_provider == "mercadopago":
        return MercadoPagoPayments(settings.mp_access_token, settings.mp_statement_descriptor)
    return FakePayments()
