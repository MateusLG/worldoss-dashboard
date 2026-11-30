import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

import httpx

from worldoss.catalog import (
    PIECE_HEIGHT_CM,
    PIECE_LENGTH_CM,
    PIECE_WEIGHT_KG,
    PIECE_WIDTH_CM,
)
from worldoss.config import Settings
from worldoss.money import money

PAC = 1
SEDEX = 2
HAND = 99  # entrega em mãos (fora do Melhor Envio)


@dataclass(frozen=True)
class ShippingOption:
    service_id: int
    name: str
    company: str
    price: Decimal
    days: int
    note: str = ""


class ShippingProvider(Protocol):
    async def quote(self, cep_to: str, pieces: int, insurance: Decimal) -> list[ShippingOption]: ...


def normalize_cep(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) != 8:
        raise ValueError("CEP inválido. Use 8 dígitos.")
    return digits


class FakeShipping:
    """Simulação local por faixa de CEP, para desenvolvimento sem credenciais."""

    # (prefixos de CEP de 2 dígitos, zona) — zona 0 é o DF.
    ZONES: tuple[tuple[range, int], ...] = (
        (range(70, 74), 0),
        (range(74, 77), 1),
        (range(30, 40), 1),
        (range(77, 80), 2),
        (range(0, 30), 2),
        (range(80, 100), 3),
        (range(40, 64), 3),
        (range(64, 70), 4),
    )
    PAC_BASE = (19.90, 24.90, 29.90, 34.90, 44.90)
    PAC_DAYS = (3, 5, 7, 9, 12)
    SEDEX_DAYS = (1, 2, 3, 4, 6)
    EXTRA_PIECE = 4.00
    SEDEX_FACTOR = 1.8

    def __init__(self, origin_cep: str) -> None:
        self.origin_cep = normalize_cep(origin_cep)

    def _zone(self, cep: str) -> int:
        prefix = int(cep[:2])
        return next(zone for prefixes, zone in self.ZONES if prefix in prefixes)

    async def quote(self, cep_to: str, pieces: int, insurance: Decimal) -> list[ShippingOption]:
        zone = self._zone(normalize_cep(cep_to))
        pac = Decimal(str(self.PAC_BASE[zone] + self.EXTRA_PIECE * (pieces - 1)))
        company = "Correios (simulação)"
        return [
            ShippingOption(PAC, "PAC", company, money(pac), self.PAC_DAYS[zone]),
            ShippingOption(
                SEDEX,
                "SEDEX",
                company,
                money(pac * Decimal(str(self.SEDEX_FACTOR))),
                self.SEDEX_DAYS[zone],
            ),
        ]


class MelhorEnvioShipping:
    def __init__(
        self,
        origin_cep: str,
        token: str,
        sandbox: bool,
        user_agent: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.origin_cep = normalize_cep(origin_cep)
        self.base_url = (
            "https://sandbox.melhorenvio.com.br" if sandbox else "https://melhorenvio.com.br"
        )
        self.headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": user_agent,
        }
        self.transport = transport

    async def quote(self, cep_to: str, pieces: int, insurance: Decimal) -> list[ShippingOption]:
        body = {
            "from": {"postal_code": self.origin_cep},
            "to": {"postal_code": normalize_cep(cep_to)},
            "products": [
                {
                    "id": "rashguard",
                    "width": PIECE_WIDTH_CM,
                    "height": PIECE_HEIGHT_CM,
                    "length": PIECE_LENGTH_CM,
                    "weight": PIECE_WEIGHT_KG,
                    "insurance_value": float(money(insurance / pieces)),
                    "quantity": pieces,
                }
            ],
            "options": {"receipt": False, "own_hand": False},
            "services": f"{PAC},{SEDEX}",
        }
        async with httpx.AsyncClient(
            base_url=self.base_url, headers=self.headers, transport=self.transport, timeout=15
        ) as client:
            resp = await client.post("/api/v2/me/shipment/calculate", json=body)
        if resp.status_code == 422:
            raise ValueError("CEP não encontrado para cálculo de frete.")
        resp.raise_for_status()
        options = []
        for item in resp.json():
            if item.get("error"):
                continue
            options.append(
                ShippingOption(
                    service_id=int(item["id"]),
                    name=str(item["name"]),
                    company=str(item.get("company", {}).get("name", "Correios")),
                    price=money(item.get("custom_price") or item["price"]),
                    days=int(item.get("custom_delivery_time") or item["delivery_time"]),
                )
            )
        return options


def parse_cep_ranges(spec: str) -> list[tuple[int, int]]:
    """Faixas de CEP separadas por vírgula; aceita CEP com ou sem hífen.

    "70000-000-72799-999, 73000000-73699999" -> [(70000000, 72799999), (73000000, 73699999)]
    """
    ranges = []
    for part in spec.split(","):
        ceps = [int(normalize_cep(c)) for c in re.findall(r"\d{5}-?\d{3}", part)]
        if not ceps:
            continue
        lo, hi = ceps[0], ceps[-1]
        ranges.append((min(lo, hi), max(lo, hi)))
    return ranges


class WithHandDelivery:
    """Acrescenta a entrega em mãos às opções dos Correios para os CEPs atendidos."""

    def __init__(self, inner: ShippingProvider, price: Decimal, ceps: str, note: str) -> None:
        self.inner = inner
        self.price = money(price)
        self.ranges = parse_cep_ranges(ceps)
        self.note = note

    def covers(self, cep: str) -> bool:
        n = int(normalize_cep(cep))
        return any(lo <= n <= hi for lo, hi in self.ranges)

    async def quote(self, cep_to: str, pieces: int, insurance: Decimal) -> list[ShippingOption]:
        options = await self.inner.quote(cep_to, pieces, insurance)
        if self.covers(cep_to):
            hand = ShippingOption(HAND, "Entrega em mãos", "World OSS", self.price, 0, self.note)
            options = [hand, *options]
        return options


def is_hand_delivery(shipping_service: dict[str, object]) -> bool:
    return shipping_service.get("service_id") == HAND


def get_shipping_provider(settings: Settings) -> ShippingProvider:
    inner: ShippingProvider
    if settings.shipping_provider == "melhorenvio":
        inner = MelhorEnvioShipping(
            settings.origin_cep,
            settings.melhorenvio_token,
            settings.melhorenvio_sandbox,
            settings.melhorenvio_user_agent,
        )
    else:
        inner = FakeShipping(settings.origin_cep)
    if not settings.hand_delivery:
        return inner
    return WithHandDelivery(
        inner,
        settings.hand_delivery_price,
        settings.hand_delivery_ceps,
        settings.hand_delivery_note,
    )
