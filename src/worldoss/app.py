import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from worldoss.admin import make_router
from worldoss.catalog import (
    FIT_LABEL,
    PRODUCTS,
    CartItem,
    Product,
    items_subtotal,
    total_pieces,
)
from worldoss.config import Settings, get_settings
from worldoss.cpf import is_valid_cpf, normalize_cpf
from worldoss.db import make_engine, make_sessionmaker
from worldoss.emails import enqueue, on_status_change, worker
from worldoss.models import Coupon, Order
from worldoss.payments import (
    Address,
    CardData,
    Payer,
    PaymentItem,
    PaymentProvider,
    PaymentRequest,
    get_payment_provider,
    verify_webhook,
)
from worldoss.pricing import CouponError, Totals, compute_totals
from worldoss.schemas import CouponIn, OrderIn, QuoteIn
from worldoss.shipping import ShippingOption, ShippingProvider, get_shipping_provider

log = logging.getLogger("worldoss")


def money_str(value: Decimal) -> str:
    return f"{value:.2f}"


def option_out(o: ShippingOption) -> dict[str, Any]:
    return {**asdict(o), "price": money_str(o.price)}


def totals_out(t: Totals) -> dict[str, str]:
    return {
        "subtotal": money_str(t.subtotal),
        "discount": money_str(t.discount),
        "shipping": money_str(t.shipping),
        "total": money_str(t.total),
    }


def product_out(p: Product) -> dict[str, Any]:
    return {
        "slug": p.slug,
        "name": p.name,
        "collection": p.collection,
        "batch": p.batch,
        "price": money_str(p.price),
        "sizes": {fit: list(sizes) for fit, sizes in p.sizes.items()},
    }


def order_lines(items: list[CartItem]) -> list[dict[str, Any]]:
    """Congela nome e preço no pedido: o catálogo pode mudar depois."""
    return [
        {
            "product": i.product,
            "name": PRODUCTS[i.product].name,
            "batch": PRODUCTS[i.product].batch,
            "fit": i.fit,
            "size": i.size,
            "qty": i.qty,
            "unit_price": money_str(PRODUCTS[i.product].price),
        }
        for i in items
    ]


def payment_description(lines: list[dict[str, Any]]) -> str:
    qty_by_name: dict[str, int] = {}
    for line in lines:
        label = f"{line['name']} ({line['batch']})"
        qty_by_name[label] = qty_by_name.get(label, 0) + line["qty"]
    return " + ".join(f"{qty}x {label}" for label, qty in qty_by_name.items())


def order_out(order: Order) -> dict[str, Any]:
    return {
        "id": order.id,
        "status": order.status,
        "created_at": order.created_at.isoformat(),
        "items": order.items,
        "subtotal": money_str(order.subtotal),
        "discount": money_str(order.discount),
        "shipping_cost": money_str(order.shipping_cost),
        "total": money_str(order.total),
        "shipping_service": order.shipping_service,
        "coupon": order.coupon_code,
        "payment_method": order.payment_method,
        "customer": {"first_name": order.customer.get("name", "").split(" ")[0]},
        "payment": order.payment_data,
        "fulfillment": order.fulfillment or "pending",
        "tracking_code": order.tracking_code,
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    sessions = make_sessionmaker(make_engine(settings.database_url))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(worker(sessions, settings)) if settings.email_worker else None
        yield
        if task is not None:
            task.cancel()

    app = FastAPI(title="World OSS Checkout", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.shipping = get_shipping_provider(settings)
    app.state.payments = get_payment_provider(settings)

    def session(request: Request) -> Iterator[Session]:
        with request.app.state.sessions() as s:
            yield s

    def shipping(request: Request) -> ShippingProvider:
        provider: ShippingProvider = request.app.state.shipping
        return provider

    def payments(request: Request) -> PaymentProvider:
        provider: PaymentProvider = request.app.state.payments
        return provider

    Db = Annotated[Session, Depends(session)]
    Ship = Annotated[ShippingProvider, Depends(shipping)]
    Pay = Annotated[PaymentProvider, Depends(payments)]

    def pieces_or_422(items: list[CartItem]) -> int:
        try:
            return total_pieces(items)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    async def quote_or_422(
        provider: ShippingProvider, cep: str, pieces: int, subtotal: Decimal
    ) -> list[ShippingOption]:
        try:
            return await provider.quote(cep, pieces, subtotal)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        except httpx.HTTPError as e:
            log.exception("falha na cotação de frete")
            raise HTTPException(
                502, "Não foi possível calcular o frete agora. Tente de novo."
            ) from e

    def load_coupon(db: Session, code: str | None) -> Coupon | None:
        if not code:
            return None
        coupon = db.get(Coupon, code.strip().upper())
        if coupon is None:
            raise HTTPException(422, "Cupom inválido.")
        return coupon

    def totals_or_422(subtotal: Decimal, shipping_cost: Decimal, coupon: Coupon | None) -> Totals:
        try:
            return compute_totals(subtotal, shipping_cost, coupon, datetime.now(UTC))
        except CouponError as e:
            raise HTTPException(422, str(e)) from e

    def set_status(db: Session, order: Order, status: str) -> None:
        old = order.status
        order.status = status
        on_status_change(db, order, old)
        if status == "paid" and order.coupon_code and not order.coupon_counted:
            coupon = db.get(Coupon, order.coupon_code)
            if coupon is not None:
                coupon.uses += 1
            order.coupon_counted = True

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        return {
            "products": [product_out(p) for p in PRODUCTS.values()],
            "fit_labels": FIT_LABEL,
            "payment_provider": settings.payment_provider,
            "shipping_provider": settings.shipping_provider,
            "mp_public_key": settings.mp_public_key,
        }

    @app.get("/api/products/{slug}")
    def product(slug: str) -> dict[str, Any]:
        found = PRODUCTS.get(slug)
        if found is None:
            raise HTTPException(404, "Produto não encontrado.")
        return product_out(found)

    @app.post("/api/shipping/quote")
    async def shipping_quote(body: QuoteIn, provider: Ship) -> dict[str, Any]:
        pieces = pieces_or_422(body.items)
        subtotal = items_subtotal(body.items)
        options = await quote_or_422(provider, body.cep, pieces, subtotal)
        return {
            "pieces": pieces,
            "subtotal": money_str(subtotal),
            "options": [option_out(o) for o in options],
        }

    @app.post("/api/coupons/validate")
    async def coupon_validate(body: CouponIn, db: Db, provider: Ship) -> dict[str, Any]:
        pieces = pieces_or_422(body.items)
        subtotal = items_subtotal(body.items)
        coupon = load_coupon(db, body.code)
        assert coupon is not None
        shipping_cost = Decimal("0")
        if body.cep and body.shipping_service_id:
            options = await quote_or_422(provider, body.cep, pieces, subtotal)
            chosen = next((o for o in options if o.service_id == body.shipping_service_id), None)
            shipping_cost = chosen.price if chosen else Decimal("0")
        totals = totals_or_422(subtotal, shipping_cost, coupon)
        return {"code": coupon.code, "kind": coupon.kind, **totals_out(totals)}

    @app.post("/api/orders", status_code=201)
    async def create_order(body: OrderIn, db: Db, ship: Ship, pay: Pay) -> dict[str, Any]:
        pieces = pieces_or_422(body.items)
        subtotal = items_subtotal(body.items)
        cpf = normalize_cpf(body.customer.cpf)
        if not is_valid_cpf(cpf):
            raise HTTPException(422, "CPF inválido.")
        card = None
        if body.payment.method == "card":
            if not body.payment.card_token or not body.payment.payment_method_id:
                raise HTTPException(422, "Dados do cartão incompletos.")
            card = CardData(
                body.payment.card_token, body.payment.payment_method_id, body.payment.payment_type
            )

        options = await quote_or_422(ship, body.address.cep, pieces, subtotal)
        chosen = next((o for o in options if o.service_id == body.shipping_service_id), None)
        if chosen is None:
            raise HTTPException(409, "A opção de frete mudou. Calcule o frete de novo.")
        coupon = load_coupon(db, body.coupon)
        totals = totals_or_422(subtotal, chosen.price, coupon)

        address = body.address.model_dump()
        address["state"] = address["state"].upper()
        customer = {**body.customer.model_dump(), "cpf": cpf}
        order = Order(
            status="awaiting_payment",
            items=order_lines(body.items),
            subtotal=totals.subtotal,
            discount=totals.discount,
            shipping_cost=totals.shipping,
            total=totals.total,
            shipping_service=option_out(chosen),
            coupon_code=coupon.code if coupon else None,
            customer=customer,
            address=address,
            payment_method=body.payment.method,
            payment_data={},
        )
        db.add(order)
        db.commit()

        req = PaymentRequest(
            order_id=order.id,
            total=totals.total,
            description=payment_description(order.items),
            method=body.payment.method,
            payer=Payer(customer["name"], customer["email"], cpf, customer["phone"]),
            address=Address(**{**address, "cep": address["cep"].replace("-", "")}),
            card=card,
            items=tuple(
                PaymentItem(
                    code=line["product"],
                    title=line["name"],
                    description=f"{FIT_LABEL[line['fit']]} {line['size']}",
                    unit_price=Decimal(line["unit_price"]),
                    quantity=line["qty"],
                )
                for line in order.items
            ),
        )
        try:
            result = await pay.create(req)
        except httpx.HTTPStatusError as e:
            log.error("pagamento recusado pelo provedor: %s", e.response.text)
            set_status(db, order, "failed")
            db.commit()
            raise HTTPException(
                402, "O pagamento não foi aceito. Revise os dados e tente de novo."
            ) from e
        except httpx.HTTPError as e:
            log.exception("falha ao falar com o provedor de pagamento")
            set_status(db, order, "failed")
            db.commit()
            raise HTTPException(502, "Não conseguimos processar o pagamento agora.") from e

        order.provider_order_id = result.provider_id
        order.payment_data = result.public_data()
        set_status(db, order, result.status)
        if order.status == "awaiting_payment" and order.payment_method in {"pix", "boleto"}:
            enqueue(db, order, "received")
        db.commit()
        return order_out(order)

    @app.get("/api/orders/{order_id}")
    def get_order(order_id: str, db: Db) -> dict[str, Any]:
        order = db.get(Order, order_id)
        if order is None:
            raise HTTPException(404, "Pedido não encontrado.")
        return order_out(order)

    @app.post("/api/webhooks/mercadopago")
    async def mp_webhook(request: Request, db: Db, pay: Pay) -> dict[str, str]:
        payload: dict[str, Any] = await request.json()
        data_id = request.query_params.get("data.id") or str(payload.get("data", {}).get("id", ""))
        signature = request.headers.get("x-signature", "")
        request_id = request.headers.get("x-request-id", "")
        if not verify_webhook(signature, request_id, data_id, settings.mp_webhook_secret):
            raise HTTPException(401, "assinatura inválida")
        order = db.query(Order).filter(Order.provider_order_id == data_id).one_or_none()
        if order is None:
            return {"result": "ignored"}
        set_status(db, order, await pay.fetch_status(data_id))
        db.commit()
        return {"result": "ok"}

    if settings.payment_provider == "fake":

        @app.post("/api/fake/pay/{order_id}")
        def fake_pay(order_id: str, db: Db) -> dict[str, Any]:
            order = db.get(Order, order_id)
            if order is None:
                raise HTTPException(404, "Pedido não encontrado.")
            set_status(db, order, "paid")
            db.commit()
            return order_out(order)

    app.include_router(make_router(settings))

    if settings.site_dir is not None or settings.admin_dir is not None:

        @app.middleware("http")
        async def html_no_cache(request: Request, call_next: Any) -> Any:
            # Páginas sempre revalidam; CSS/JS levam ?v= no link.
            response = await call_next(request)
            if response.headers.get("content-type", "").startswith("text/html"):
                response.headers["Cache-Control"] = "no-cache"
            return response

    if settings.admin_dir is not None:
        app.mount("/admin", StaticFiles(directory=settings.admin_dir, html=True), name="admin")
    if settings.site_dir is not None:
        app.mount("/", StaticFiles(directory=settings.site_dir, html=True), name="site")

    return app
