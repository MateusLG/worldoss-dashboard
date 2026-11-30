from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from worldoss.app import create_app
from worldoss.config import Settings
from worldoss.db import add_missing_columns
from worldoss.models import Coupon
from worldoss.pricing import CouponError, check_coupon

PASSWORD = "senha-de-teste-do-painel"
ITEMS = [{"product": "jesus-saves-bro", "fit": "M", "size": "G", "qty": 2}]
ADDRESS = {
    "cep": "01310-100",
    "street": "Av. Paulista",
    "number": "1000",
    "complement": "",
    "district": "Bela Vista",
    "city": "São Paulo",
    "state": "SP",
}


def customer(cpf: str = "123.456.789-09", opt_in: bool = False) -> dict[str, Any]:
    return {
        "name": "Ana Paula Lima",
        "email": "ana@example.com",
        "cpf": cpf,
        "phone": "(61) 98189-9325",
        "marketing_opt_in": opt_in,
    }


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(Settings(database_url="sqlite://", site_dir=None, admin_password=PASSWORD))
    with app.state.sessions() as s:
        s.add(Coupon(code="PERC10", kind="percent", value=Decimal("10")))
        s.commit()
    with TestClient(app) as c:
        yield c


def login(c: TestClient) -> None:
    assert c.post("/api/admin/login", json={"password": PASSWORD}).status_code == 200


def place(c: TestClient, pay: bool = True, **kw: Any) -> str:
    body = {
        "items": ITEMS,
        "customer": customer(),
        "address": ADDRESS,
        "shipping_service_id": 1,
        "payment": {"method": "pix"},
        **kw,
    }
    r = c.post("/api/orders", json=body)
    assert r.status_code == 201, r.text
    oid: str = r.json()["id"]
    if pay:
        assert c.post(f"/api/fake/pay/{oid}").status_code == 200
    return oid


def test_admin_requires_login(client: TestClient) -> None:
    assert client.get("/api/admin/orders").status_code == 401
    assert client.post("/api/admin/login", json={"password": "errada"}).status_code == 401
    login(client)
    assert client.get("/api/admin/me").status_code == 200
    client.post("/api/admin/logout")
    assert client.get("/api/admin/me").status_code == 401


def test_admin_disabled_without_password() -> None:
    app = create_app(Settings(database_url="sqlite://", site_dir=None, admin_password=""))
    with TestClient(app) as c:
        assert c.post("/api/admin/login", json={"password": "x"}).status_code == 503
        assert c.get("/api/admin/orders").status_code == 503


def test_login_lockout(client: TestClient) -> None:
    for _ in range(5):
        assert client.post("/api/admin/login", json={"password": "errada"}).status_code == 401
    r = client.post("/api/admin/login", json={"password": PASSWORD})
    assert r.status_code == 429


def test_tampered_cookie_rejected(client: TestClient) -> None:
    login(client)
    token = client.cookies.get("wo_admin")
    assert token
    exp, _, sig = token.partition(".")
    client.cookies.set("wo_admin", f"{int(exp) + 9999}.{sig}", path="/api/admin")
    assert client.get("/api/admin/me").status_code == 401


def test_orders_list_filter_and_fulfillment(client: TestClient) -> None:
    paid = place(client, coupon="perc10")
    pending = place(client, pay=False)
    login(client)
    data = client.get("/api/admin/orders").json()
    assert data["total"] == 2
    assert client.get("/api/admin/orders?status=paid").json()["orders"][0]["id"] == paid
    assert client.get("/api/admin/orders?coupon=perc10").json()["total"] == 1
    assert client.get("/api/admin/orders?q=ana").json()["total"] == 2
    assert client.get("/api/admin/orders?q=12345").json()["total"] == 2

    r = client.patch(
        f"/api/admin/orders/{paid}",
        json={"fulfillment": "shipped", "tracking_code": "qb123456789br", "admin_note": "ok"},
    )
    assert r.status_code == 200
    assert r.json()["fulfillment"] == "shipped"
    assert r.json()["tracking_code"] == "QB123456789BR"
    assert client.get("/api/admin/orders?fulfillment=shipped").json()["total"] == 1

    assert (
        client.patch(f"/api/admin/orders/{pending}", json={"fulfillment": "shipped"}).status_code
        == 409
    )
    assert client.patch(f"/api/admin/orders/{paid}", json={"cancel": True}).status_code == 409
    r = client.patch(f"/api/admin/orders/{pending}", json={"cancel": True})
    assert r.json()["status"] == "cancelled"

    full = client.get(f"/api/admin/orders/{paid}").json()
    assert full["customer"]["email"] == "ana@example.com"
    assert full["admin_note"] == "ok"


def test_orders_csv(client: TestClient) -> None:
    place(client)
    login(client)
    r = client.get("/api/admin/orders.csv")
    assert r.status_code == 200
    assert "pedido;data;status" in r.text
    assert "Ana Paula Lima" in r.text


def test_coupon_crud_and_stats(client: TestClient) -> None:
    login(client)
    r = client.post(
        "/api/admin/coupons",
        json={
            "code": "blackoss",
            "kind": "percent",
            "value": "25",
            "max_uses": 2,
            "description": "Black Friday",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["code"] == "BLACKOSS"
    assert (
        client.post(
            "/api/admin/coupons", json={"code": "BLACKOSS", "kind": "fixed", "value": "5"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/admin/coupons", json={"code": "X1", "kind": "percent", "value": "150"}
        ).status_code
        == 422
    )

    place(client, coupon="blackoss")
    rows = {c["code"]: c for c in client.get("/api/admin/coupons").json()}
    assert rows["BLACKOSS"]["uses"] == 1
    assert rows["BLACKOSS"]["paid_orders"] == 1
    assert rows["BLACKOSS"]["discount_given"] == "75.00"
    assert rows["BLACKOSS"]["status"] == "active"

    r = client.patch("/api/admin/coupons/blackoss", json={"active": False})
    assert r.json()["status"] == "inactive"
    assert client.delete("/api/admin/coupons/BLACKOSS").status_code == 409
    assert client.delete("/api/admin/coupons/PERC10").status_code == 200


def test_scheduled_coupon_not_valid_yet(client: TestClient) -> None:
    login(client)
    start = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    r = client.post(
        "/api/admin/coupons",
        json={"code": "NATAL", "kind": "fixed", "value": "30", "starts_at": start},
    )
    assert r.json()["status"] == "scheduled"
    r = client.post("/api/coupons/validate", json={"code": "natal", "items": ITEMS})
    assert r.status_code == 422
    assert "ainda não" in r.json()["detail"]


def test_check_coupon_start_naive_datetime() -> None:
    c = Coupon(
        code="A",
        kind="fixed",
        value=Decimal("1"),
        min_subtotal=Decimal("0"),
        uses=0,
        active=True,
        starts_at=datetime.now() + timedelta(days=1),
    )
    with pytest.raises(CouponError):
        check_coupon(c, Decimal("100"), datetime.now(UTC))


def test_customers_crm(client: TestClient) -> None:
    place(client, customer=customer(opt_in=True))
    place(client, customer=customer(opt_in=True))
    place(client, pay=False, customer=customer(cpf="529.982.247-25"))
    login(client)
    data = client.get("/api/admin/customers").json()
    assert data["total"] == 2
    top = data["customers"][0]
    assert top["paid_orders"] == 2
    assert Decimal(top["spent"]) >= Decimal("600.00")  # 2 pedidos de 2 peças + frete
    assert {"repeat", "vip"} <= set(top["segments"])
    assert top["opt_in"] is True
    assert data["counts"]["lost"] == 1
    assert client.get("/api/admin/customers?segment=lost").json()["total"] == 1
    assert client.get("/api/admin/customers?opt_in=true").json()["total"] == 1

    r = client.patch(
        f"/api/admin/customers/{top['cpf']}",
        json={"tags": ["Professor", "equipe"], "note": "academia X"},
    )
    assert r.status_code == 200
    assert r.json()["tags"] == ["equipe", "professor"]
    assert len(r.json()["orders_list"]) == 2
    assert client.get("/api/admin/customers?segment=professor").json()["total"] == 1
    assert "aceita_promocoes" in client.get("/api/admin/customers.csv").text


def test_dashboard(client: TestClient) -> None:
    place(client)
    place(client, pay=False)
    login(client)
    d = client.get("/api/admin/dashboard?days=7").json()
    assert d["kpis"]["paid_orders"] == 1
    assert d["kpis"]["orders"] == 2
    assert d["kpis"]["conversion"] == 50.0
    assert d["kpis"]["pieces"] == 2
    assert len(d["series"]) == 8
    assert sum(p["orders"] for p in d["series"]) == 1
    assert d["by_product"][0]["key"] == "Rash Guard Jesus Saves Bro"
    assert d["by_product"][0]["count"] == 2
    assert d["to_ship"]["pending"] == 1


def test_add_missing_columns_on_old_table() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE coupons (code VARCHAR(40) PRIMARY KEY, kind VARCHAR(20))"))
    add_missing_columns(engine)
    with engine.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(coupons)"))}
    assert {"starts_at", "description", "active"} <= cols


def test_admin_dir_is_served(tmp_path: Any) -> None:
    (tmp_path / "index.html").write_text("<!doctype html><title>Painel</title>", encoding="utf-8")
    app = create_app(
        Settings(
            database_url="sqlite://", site_dir=None, admin_password=PASSWORD, admin_dir=tmp_path
        )
    )
    with TestClient(app) as c:
        r = c.get("/admin/")
        assert r.status_code == 200
        assert "Painel" in r.text
        assert r.headers["cache-control"] == "no-cache"
