import json
from decimal import Decimal

import httpx
import pytest

from worldoss.shipping import FakeShipping, MelhorEnvioShipping, normalize_cep


def test_normalize_cep() -> None:
    assert normalize_cep("72.000-000") == "72000000"
    with pytest.raises(ValueError):
        normalize_cep("7200")


async def test_fake_returns_pac_and_sedex() -> None:
    opts = await FakeShipping("70040010").quote("01310100", 1, Decimal("150"))
    by_id = {o.service_id: o for o in opts}
    assert set(by_id) == {1, 2}
    assert by_id[1].name == "PAC"
    assert by_id[2].price > by_id[1].price
    assert by_id[2].days < by_id[1].days


async def test_fake_far_costs_more_than_near() -> None:
    fake = FakeShipping("70040010")
    near = (await fake.quote("72000000", 1, Decimal("150")))[0]
    far = (await fake.quote("69000000", 1, Decimal("150")))[0]
    assert far.price > near.price


async def test_fake_more_pieces_cost_more() -> None:
    fake = FakeShipping("70040010")
    one = (await fake.quote("01310100", 1, Decimal("150")))[0]
    three = (await fake.quote("01310100", 3, Decimal("450")))[0]
    assert three.price > one.price


async def test_melhorenvio_request_and_parsing() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=[
                {
                    "id": 1,
                    "name": "PAC",
                    "custom_price": "27.40",
                    "price": "29.00",
                    "custom_delivery_time": 6,
                    "company": {"id": 1, "name": "Correios"},
                },
                {"id": 2, "name": "SEDEX", "error": "Serviço indisponível para o trecho."},
            ],
        )

    me = MelhorEnvioShipping(
        origin_cep="70040010",
        token="tok",
        sandbox=True,
        user_agent="App (a@b.c)",
        transport=httpx.MockTransport(handler),
    )
    opts = await me.quote("01310-100", 2, Decimal("300"))

    assert seen["url"] == "https://sandbox.melhorenvio.com.br/api/v2/me/shipment/calculate"
    headers = seen["headers"]
    assert isinstance(headers, dict)
    assert headers["authorization"] == "Bearer tok"
    assert headers["user-agent"] == "App (a@b.c)"
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["from"] == {"postal_code": "70040010"}
    assert body["to"] == {"postal_code": "01310100"}
    assert body["services"] == "1,2"
    assert body["products"][0]["quantity"] == 2
    assert body["products"][0]["insurance_value"] == 150.0
    assert len(opts) == 1
    assert opts[0].price == Decimal("27.40")
    assert opts[0].days == 6
    assert opts[0].company == "Correios"


async def test_melhorenvio_invalid_cep_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "The given data was invalid."})

    me = MelhorEnvioShipping("70040010", "tok", True, "App (a@b.c)", httpx.MockTransport(handler))
    with pytest.raises(ValueError):
        await me.quote("00000000", 1, Decimal("150"))
