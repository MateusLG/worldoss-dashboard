"""Painel administrativo: pedidos, cupons, CRM e dashboard (rotas /api/admin)."""

import csv
import hashlib
import hmac
import io
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from worldoss.config import Settings
from worldoss.emails import (
    email_out,
    get_sender,
    on_fulfillment_change,
    on_status_change,
    process_outbox,
    render,
    resend,
)
from worldoss.models import Coupon, CustomerNote, EmailMessage, Order
from worldoss.shipping import is_hand_delivery

TZ = ZoneInfo("America/Sao_Paulo")
COOKIE = "wo_admin"
PAID = "paid"
LOST = {"awaiting_payment", "expired", "failed", "cancelled"}
FULFILLMENT = ("pending", "preparing", "shipped", "delivered")
VIP_SPEND = Decimal("450.00")  # 3 peças ou mais
INACTIVE_DAYS = 90
MAX_LOGIN_FAILS = 5
LOCK_SECONDS = 600


def money(v: Decimal) -> str:
    return f"{v:.2f}"


def aware(dt: datetime | None) -> datetime | None:
    # SQLite devolve datetime sem fuso; tudo é gravado em UTC.
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def iso(dt: datetime | None) -> str | None:
    d = aware(dt)
    return d.isoformat() if d else None


def digits(s: str) -> str:
    return "".join(c for c in s if c.isdigit())


# ---------- sessão ----------


def _key(settings: Settings) -> bytes:
    # Deriva da senha: trocar a senha derruba todas as sessões abertas.
    return hashlib.sha256(b"worldoss-admin:" + settings.admin_password.encode()).digest()


def make_token(settings: Settings, now: float) -> str:
    exp = str(int(now + settings.admin_session_hours * 3600))
    sig = hmac.new(_key(settings), exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def token_ok(settings: Settings, token: str, now: float) -> bool:
    exp, _, sig = token.partition(".")
    if not exp.isdigit() or int(exp) < now:
        return False
    good = hmac.new(_key(settings), exp.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good)


@dataclass
class LoginGuard:
    fails: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))

    def check(self, ip: str, now: float) -> None:
        recent = [t for t in self.fails[ip] if now - t < LOCK_SECONDS]
        self.fails[ip] = recent
        if len(recent) >= MAX_LOGIN_FAILS:
            raise HTTPException(429, "Muitas tentativas. Espere alguns minutos.")

    def fail(self, ip: str, now: float) -> None:
        self.fails[ip].append(now)

    def reset(self, ip: str) -> None:
        self.fails.pop(ip, None)


# ---------- entradas ----------


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class OrderPatch(BaseModel):
    fulfillment: Literal["pending", "preparing", "shipped", "delivered"] | None = None
    tracking_code: str | None = Field(default=None, max_length=40)
    admin_note: str | None = Field(default=None, max_length=4000)
    cancel: bool = False


class CouponBody(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    kind: Literal["percent", "fixed", "free_shipping"]
    value: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("10000"))
    min_subtotal: Decimal = Field(default=Decimal("0"), ge=0)
    max_uses: int | None = Field(default=None, ge=1)
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    description: str | None = Field(default=None, max_length=120)
    active: bool = True


class CouponPatch(BaseModel):
    value: Decimal | None = Field(default=None, ge=0, le=Decimal("10000"))
    min_subtotal: Decimal | None = Field(default=None, ge=0)
    max_uses: int | None = Field(default=None, ge=1)
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    description: str | None = Field(default=None, max_length=120)
    active: bool | None = None


class CustomerPatch(BaseModel):
    tags: list[Annotated[str, Field(min_length=1, max_length=30)]] | None = Field(
        default=None, max_length=20
    )
    note: str | None = Field(default=None, max_length=4000)


# ---------- saídas ----------


def order_row(o: Order) -> dict[str, Any]:
    c = o.customer
    return {
        "id": o.id,
        "created_at": iso(o.created_at),
        "status": o.status,
        "fulfillment": o.fulfillment or "pending",
        "tracking_code": o.tracking_code,
        "total": money(o.total),
        "discount": money(o.discount),
        "coupon": o.coupon_code,
        "payment_method": o.payment_method,
        "pieces": sum(int(i["qty"]) for i in o.items),
        "customer_name": c.get("name", ""),
        "customer_cpf": digits(c.get("cpf", "")),
        "city": f"{o.address.get('city', '')}/{o.address.get('state', '')}",
        "hand": is_hand_delivery(o.shipping_service),
    }


def order_full(o: Order) -> dict[str, Any]:
    return {
        **order_row(o),
        "items": o.items,
        "subtotal": money(o.subtotal),
        "shipping_cost": money(o.shipping_cost),
        "shipping_service": o.shipping_service,
        "customer": o.customer,
        "address": o.address,
        "payment": o.payment_data,
        "provider_order_id": o.provider_order_id,
        "admin_note": o.admin_note or "",
        "updated_at": iso(o.updated_at),
    }


def coupon_status(c: Coupon, now: datetime) -> str:
    if not c.active:
        return "inactive"
    starts, ends = aware(c.starts_at), aware(c.expires_at)
    if starts and starts > now:
        return "scheduled"
    if ends and ends <= now:
        return "expired"
    if c.max_uses is not None and c.uses >= c.max_uses:
        return "exhausted"
    return "active"


@dataclass
class CouponStats:
    orders: int = 0
    revenue: Decimal = Decimal("0")
    discount: Decimal = Decimal("0")


def coupon_out(c: Coupon, st: CouponStats, now: datetime) -> dict[str, Any]:
    return {
        "code": c.code,
        "kind": c.kind,
        "value": money(c.value),
        "min_subtotal": money(c.min_subtotal),
        "max_uses": c.max_uses,
        "uses": c.uses,
        "starts_at": iso(c.starts_at),
        "expires_at": iso(c.expires_at),
        "description": c.description or "",
        "active": c.active,
        "status": coupon_status(c, now),
        "created_at": iso(c.created_at),
        "paid_orders": st.orders,
        "revenue": money(st.revenue),
        "discount_given": money(st.discount),
    }


# ---------- CRM ----------


@dataclass
class Customer:
    cpf: str
    name: str = ""
    email: str = ""
    phone: str = ""
    city: str = ""
    opt_in: bool = False
    orders: int = 0
    paid_orders: int = 0
    pieces: int = 0
    spent: Decimal = Decimal("0")
    first_at: datetime | None = None
    last_at: datetime | None = None
    last_paid_at: datetime | None = None
    lost_orders: int = 0
    coupons: set[str] = field(default_factory=set)
    order_ids: list[str] = field(default_factory=list)


def build_customers(orders: list[Order]) -> dict[str, Customer]:
    out: dict[str, Customer] = {}
    for o in sorted(orders, key=lambda x: aware(x.created_at) or datetime.min.replace(tzinfo=UTC)):
        cpf = digits(o.customer.get("cpf", ""))
        if not cpf:
            continue
        c = out.setdefault(cpf, Customer(cpf))
        created = aware(o.created_at)
        # Dados de contato: os do pedido mais recente valem.
        c.name = o.customer.get("name", c.name)
        c.email = o.customer.get("email", c.email)
        c.phone = o.customer.get("phone", c.phone)
        c.city = f"{o.address.get('city', '')}/{o.address.get('state', '')}"
        # Consentimento: vale o do pedido mais recente (pode ter sido retirado).
        c.opt_in = bool(o.customer.get("marketing_opt_in", False))
        c.orders += 1
        c.order_ids.append(o.id)
        c.first_at = c.first_at or created
        c.last_at = created
        if o.coupon_code:
            c.coupons.add(o.coupon_code)
        if o.status == PAID:
            c.paid_orders += 1
            c.spent += o.total
            c.pieces += sum(int(i["qty"]) for i in o.items)
            c.last_paid_at = created
        elif o.status in LOST:
            c.lost_orders += 1
    return out


def segments(c: Customer, now: datetime) -> list[str]:
    seg: list[str] = []
    if c.paid_orders == 0 and c.lost_orders:
        seg.append("lost")
    if c.paid_orders == 1:
        seg.append("new")
    if c.paid_orders >= 2:
        seg.append("repeat")
    if c.spent >= VIP_SPEND:
        seg.append("vip")
    if c.last_paid_at and (now - c.last_paid_at).days > INACTIVE_DAYS:
        seg.append("inactive")
    return seg


def customer_out(c: Customer, note: CustomerNote | None, now: datetime) -> dict[str, Any]:
    return {
        "cpf": c.cpf,
        "name": c.name,
        "email": c.email,
        "phone": c.phone,
        "city": c.city,
        "opt_in": c.opt_in,
        "orders": c.orders,
        "paid_orders": c.paid_orders,
        "pieces": c.pieces,
        "spent": money(c.spent),
        "avg_ticket": money(c.spent / c.paid_orders) if c.paid_orders else "0.00",
        "first_at": iso(c.first_at),
        "last_at": iso(c.last_at),
        "coupons": sorted(c.coupons),
        "segments": segments(c, now),
        "tags": note.tags if note else [],
        "note": note.note if note else "",
    }


# ---------- dashboard ----------


def dashboard(orders: list[Order], days: int, now: datetime) -> dict[str, Any]:
    start = now - timedelta(days=days)
    prev_start = start - timedelta(days=days)

    def in_range(o: Order, a: datetime, b: datetime) -> bool:
        d = aware(o.created_at)
        return d is not None and a <= d < b

    cur = [o for o in orders if in_range(o, start, now + timedelta(seconds=1))]
    prev = [o for o in orders if in_range(o, prev_start, start)]

    def kpis(rows: list[Order]) -> dict[str, Any]:
        paid = [o for o in rows if o.status == PAID]
        revenue = sum((o.total for o in paid), Decimal("0"))
        pieces = sum(sum(int(i["qty"]) for i in o.items) for o in paid)
        discount = sum((o.discount for o in paid), Decimal("0"))
        return {
            "revenue": money(revenue),
            "paid_orders": len(paid),
            "orders": len(rows),
            "pieces": pieces,
            "avg_ticket": money(revenue / len(paid)) if paid else "0.00",
            "conversion": round(len(paid) / len(rows) * 100, 1) if rows else 0.0,
            "discount": money(discount),
        }

    paid = [o for o in cur if o.status == PAID]
    day_rev: dict[str, Decimal] = defaultdict(Decimal)
    day_cnt: dict[str, int] = defaultdict(int)
    for o in paid:
        d = aware(o.created_at)
        assert d is not None
        k = d.astimezone(TZ).date().isoformat()
        day_rev[k] += o.total
        day_cnt[k] += 1
    first_day = start.astimezone(TZ).date()
    series = []
    for n in range(days + 1):
        k = (first_day + timedelta(days=n)).isoformat()
        series.append({"date": k, "revenue": money(day_rev[k]), "orders": day_cnt[k]})

    def group(key_fn: Any, value: str = "revenue") -> list[dict[str, Any]]:
        agg: dict[str, dict[str, Any]] = {}
        for o in paid:
            for k, rev, qty in key_fn(o):
                row = agg.setdefault(k, {"key": k, "revenue": Decimal("0"), "count": 0})
                row["revenue"] += rev
                row["count"] += qty
        rows = sorted(agg.values(), key=lambda r: (r[value], r["count"]), reverse=True)
        return [{**r, "revenue": money(r["revenue"])} for r in rows]

    def by_product(o: Order) -> Iterator[tuple[str, Decimal, int]]:
        for i in o.items:
            yield i["name"], Decimal(i["unit_price"]) * int(i["qty"]), int(i["qty"])

    def by_size(o: Order) -> Iterator[tuple[str, Decimal, int]]:
        for i in o.items:
            yield f"{i['fit']} {i['size']}", Decimal(i["unit_price"]) * int(i["qty"]), int(i["qty"])

    def by_payment(o: Order) -> Iterator[tuple[str, Decimal, int]]:
        yield o.payment_method, o.total, 1

    def by_state(o: Order) -> Iterator[tuple[str, Decimal, int]]:
        yield o.address.get("state", "?"), o.total, 1

    def by_coupon(o: Order) -> Iterator[tuple[str, Decimal, int]]:
        yield o.coupon_code or "Sem cupom", o.total, 1

    status_count: dict[str, int] = defaultdict(int)
    for o in cur:
        status_count[o.status] += 1
    to_ship = [
        o for o in orders if o.status == PAID and (o.fulfillment or "pending") != "delivered"
    ]

    return {
        "days": days,
        "kpis": kpis(cur),
        "previous": kpis(prev),
        "series": series,
        "by_product": group(by_product),
        "by_size": group(by_size, "count"),
        "by_payment": group(by_payment),
        "by_state": group(by_state),
        "by_coupon": group(by_coupon),
        "status": dict(status_count),
        "to_ship": {
            f: sum(1 for o in to_ship if (o.fulfillment or "pending") == f) for f in FULFILLMENT[:3]
        },
    }


def csv_response(name: str, header: list[str], rows: list[list[Any]]) -> StreamingResponse:
    buf = io.StringIO()
    buf.write("﻿")  # Excel abre acentos certo com BOM
    w = csv.writer(buf, delimiter=";")
    w.writerow(header)
    w.writerows(rows)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def make_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api/admin")
    guard = LoginGuard()
    secure = settings.public_base_url.startswith("https")

    def session(request: Request) -> Iterator[Session]:
        with request.app.state.sessions() as s:
            yield s

    def enabled() -> None:
        if not settings.admin_password:
            raise HTTPException(503, "Painel desligado: defina ADMIN_PASSWORD no .env.")

    def require(request: Request) -> None:
        enabled()
        if not token_ok(settings, request.cookies.get(COOKIE, ""), time.time()):
            raise HTTPException(401, "Faça login.")

    Db = Annotated[Session, Depends(session)]
    Auth = Depends(require)

    @router.post("/login")
    def login(body: LoginIn, request: Request, response: Response) -> dict[str, bool]:
        enabled()
        ip = request.client.host if request.client else "?"
        now = time.time()
        guard.check(ip, now)
        if not hmac.compare_digest(body.password.encode(), settings.admin_password.encode()):
            guard.fail(ip, now)
            raise HTTPException(401, "Senha incorreta.")
        guard.reset(ip)
        response.set_cookie(
            COOKIE,
            make_token(settings, now),
            max_age=settings.admin_session_hours * 3600,
            httponly=True,
            samesite="strict",
            secure=secure,
            path="/api/admin",
        )
        return {"ok": True}

    @router.post("/logout")
    def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(COOKIE, path="/api/admin")
        return {"ok": True}

    @router.get("/me", dependencies=[Auth])
    def me() -> dict[str, bool]:
        return {"ok": True}

    def all_orders(db: Session) -> list[Order]:
        return list(db.scalars(select(Order)))

    # ---- dashboard ----
    @router.get("/dashboard", dependencies=[Auth])
    def get_dashboard(db: Db, days: int = 30) -> dict[str, Any]:
        days = max(1, min(days, 730))
        now = datetime.now(UTC)
        data = dashboard(all_orders(db), days, now)
        start = now - timedelta(days=days)
        msgs = list(db.scalars(select(EmailMessage)))
        data["emails"] = {
            "provider": settings.email_provider,
            "sent": sum(
                1 for m in msgs if m.status == "sent" and (aware(m.sent_at) or now) >= start
            ),
            "queued": sum(1 for m in msgs if m.status in ("queued", "sending")),
            "failed": sum(1 for m in msgs if m.status == "failed"),
            "recent": [
                email_out(m)
                for m in sorted(msgs, key=lambda m: m.id, reverse=True)
                if m.status != "skipped"
            ][:6],
        }
        return data

    # ---- e-mails ----
    @router.get("/emails/{msg_id}/preview", dependencies=[Auth])
    def email_preview(msg_id: int, db: Db) -> HTMLResponse:
        m = db.get(EmailMessage, msg_id)
        if m is None:
            raise HTTPException(404, "E-mail não encontrado.")
        html = m.html
        if not html:
            o = db.get(Order, m.order_id)
            if o is None:
                raise HTTPException(404, "Pedido não encontrado.")
            html = render(m.kind, o, settings).html
        return HTMLResponse(html, headers={"Content-Security-Policy": "script-src 'none'"})

    @router.post("/emails/{msg_id}/resend", dependencies=[Auth])
    def email_resend(msg_id: int, db: Db) -> dict[str, Any]:
        m = db.get(EmailMessage, msg_id)
        if m is None:
            raise HTTPException(404, "E-mail não encontrado.")
        if m.status in ("queued", "sending"):
            raise HTTPException(409, "Este e-mail ainda está na fila.")
        copy = resend(db, m)
        db.commit()
        return email_out(copy)

    @router.post("/emails/process", dependencies=[Auth])
    def email_process(request: Request) -> dict[str, int]:
        sent = process_outbox(request.app.state.sessions, get_sender(settings), settings)
        return {"sent": sent}

    # ---- pedidos ----
    def filter_orders(
        db: Session, status: str | None, fulfillment: str | None, q: str | None, coupon: str | None
    ) -> list[Order]:
        rows = sorted(
            all_orders(db),
            key=lambda o: aware(o.created_at) or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        if status:
            rows = [o for o in rows if o.status == status]
        if fulfillment:
            rows = [o for o in rows if (o.fulfillment or "pending") == fulfillment]
        if coupon:
            rows = [o for o in rows if (o.coupon_code or "") == coupon.upper()]
        if q:
            needle = q.strip().lower()
            num = digits(needle)
            rows = [
                o
                for o in rows
                if needle in o.id.lower()
                or needle in o.customer.get("name", "").lower()
                or needle in o.customer.get("email", "").lower()
                or (len(num) >= 3 and num in digits(o.customer.get("cpf", "")))
                or (o.tracking_code and needle in o.tracking_code.lower())
            ]
        return rows

    @router.get("/orders", dependencies=[Auth])
    def list_orders(
        db: Db,
        status: str | None = None,
        fulfillment: str | None = None,
        q: str | None = None,
        coupon: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        rows = filter_orders(db, status, fulfillment, q, coupon)
        limit = max(1, min(limit, 200))
        return {"total": len(rows), "orders": [order_row(o) for o in rows[offset : offset + limit]]}

    @router.get("/orders.csv", dependencies=[Auth])
    def orders_csv(
        db: Db,
        status: str | None = None,
        fulfillment: str | None = None,
        q: str | None = None,
        coupon: str | None = None,
    ) -> StreamingResponse:
        rows = filter_orders(db, status, fulfillment, q, coupon)
        return csv_response(
            "pedidos-worldoss.csv",
            [
                "pedido",
                "data",
                "status",
                "envio",
                "rastreio",
                "cliente",
                "email",
                "telefone",
                "cidade",
                "itens",
                "cupom",
                "desconto",
                "frete",
                "total",
                "pagamento",
            ],
            [
                [
                    o.id,
                    (aware(o.created_at) or datetime.now(UTC))
                    .astimezone(TZ)
                    .strftime("%d/%m/%Y %H:%M"),
                    o.status,
                    o.fulfillment or "pending",
                    o.tracking_code or "",
                    o.customer.get("name", ""),
                    o.customer.get("email", ""),
                    o.customer.get("phone", ""),
                    f"{o.address.get('city', '')}/{o.address.get('state', '')}",
                    " + ".join(f"{i['qty']}x {i['name']} {i['fit']}/{i['size']}" for i in o.items),
                    o.coupon_code or "",
                    money(o.discount).replace(".", ","),
                    money(o.shipping_cost).replace(".", ","),
                    money(o.total).replace(".", ","),
                    o.payment_method,
                ]
                for o in rows
            ],
        )

    def with_emails(db: Session, o: Order) -> dict[str, Any]:
        msgs = db.scalars(
            select(EmailMessage).where(EmailMessage.order_id == o.id).order_by(EmailMessage.id)
        )
        return {
            **order_full(o),
            "emails": [email_out(m) for m in msgs],
            "email_provider": settings.email_provider,
        }

    @router.get("/orders/{order_id}", dependencies=[Auth])
    def get_order(order_id: str, db: Db) -> dict[str, Any]:
        o = db.get(Order, order_id)
        if o is None:
            raise HTTPException(404, "Pedido não encontrado.")
        return with_emails(db, o)

    @router.patch("/orders/{order_id}", dependencies=[Auth])
    def patch_order(order_id: str, body: OrderPatch, db: Db) -> dict[str, Any]:
        o = db.get(Order, order_id)
        if o is None:
            raise HTTPException(404, "Pedido não encontrado.")
        if body.cancel:
            if o.status == PAID:
                raise HTTPException(
                    409, "Pedido pago: faça o estorno no Mercado Pago; o status muda sozinho."
                )
            old_status = o.status
            o.status = "cancelled"
            on_status_change(db, o, old_status)
        if body.tracking_code is not None:
            o.tracking_code = body.tracking_code.strip().upper() or None
        if body.fulfillment is not None:
            if o.status != PAID:
                raise HTTPException(409, "Só pedidos pagos andam no envio.")
            needs_code = not is_hand_delivery(o.shipping_service)
            if body.fulfillment in ("shipped", "delivered") and needs_code and not o.tracking_code:
                raise HTTPException(
                    422, "Informe o código de rastreio antes de marcar como enviado."
                )
            old_ful = o.fulfillment or "pending"
            o.fulfillment = body.fulfillment
            on_fulfillment_change(db, o, old_ful)
        if body.admin_note is not None:
            o.admin_note = body.admin_note
        db.commit()
        return with_emails(db, o)

    # ---- cupons ----
    def coupon_stats(db: Session) -> dict[str, CouponStats]:
        stats: dict[str, CouponStats] = defaultdict(CouponStats)
        for o in all_orders(db):
            if o.coupon_code and o.status == PAID:
                st = stats[o.coupon_code]
                st.orders += 1
                st.revenue += o.total
                st.discount += o.discount
        return stats

    def check_dates(starts: datetime | None, ends: datetime | None) -> None:
        if starts and ends and aware(ends) <= aware(starts):  # type: ignore[operator]
            raise HTTPException(422, "A validade precisa terminar depois do início.")

    def check_value(kind: str, value: Decimal) -> None:
        if kind == "percent" and not 0 < value <= 100:
            raise HTTPException(422, "Porcentagem entre 1 e 100.")
        if kind == "fixed" and value <= 0:
            raise HTTPException(422, "Informe o valor do desconto.")

    @router.get("/coupons", dependencies=[Auth])
    def list_coupons(db: Db) -> list[dict[str, Any]]:
        stats = coupon_stats(db)
        now = datetime.now(UTC)
        rows = sorted(
            db.scalars(select(Coupon)), key=lambda c: aware(c.created_at) or now, reverse=True
        )
        return [coupon_out(c, stats.get(c.code, CouponStats()), now) for c in rows]

    @router.post("/coupons", dependencies=[Auth], status_code=201)
    def create_coupon(body: CouponBody, db: Db) -> dict[str, Any]:
        code = body.code.upper()
        if db.get(Coupon, code) is not None:
            raise HTTPException(409, "Já existe um cupom com esse código.")
        check_value(body.kind, body.value)
        check_dates(body.starts_at, body.expires_at)
        c = Coupon(
            code=code,
            kind=body.kind,
            value=body.value if body.kind != "free_shipping" else Decimal("0"),
            min_subtotal=body.min_subtotal,
            max_uses=body.max_uses,
            uses=0,
            starts_at=body.starts_at,
            expires_at=body.expires_at,
            description=body.description or None,
            active=body.active,
        )
        db.add(c)
        db.commit()
        return coupon_out(c, CouponStats(), datetime.now(UTC))

    @router.patch("/coupons/{code}", dependencies=[Auth])
    def patch_coupon(code: str, body: CouponPatch, db: Db) -> dict[str, Any]:
        c = db.get(Coupon, code.upper())
        if c is None:
            raise HTTPException(404, "Cupom não encontrado.")
        sent = body.model_fields_set
        if "value" in sent and body.value is not None:
            check_value(c.kind, body.value)
            c.value = body.value
        if "min_subtotal" in sent and body.min_subtotal is not None:
            c.min_subtotal = body.min_subtotal
        if "max_uses" in sent:
            c.max_uses = body.max_uses
        if "starts_at" in sent:
            c.starts_at = body.starts_at
        if "expires_at" in sent:
            c.expires_at = body.expires_at
        check_dates(c.starts_at, c.expires_at)
        if "description" in sent:
            c.description = body.description or None
        if "active" in sent and body.active is not None:
            c.active = body.active
        db.commit()
        return coupon_out(c, coupon_stats(db).get(c.code, CouponStats()), datetime.now(UTC))

    @router.delete("/coupons/{code}", dependencies=[Auth])
    def delete_coupon(code: str, db: Db) -> dict[str, bool]:
        c = db.get(Coupon, code.upper())
        if c is None:
            raise HTTPException(404, "Cupom não encontrado.")
        used = db.scalars(select(Order.id).where(Order.coupon_code == c.code).limit(1)).first()
        if used is not None:
            raise HTTPException(409, "Cupom já usado em pedidos: desative em vez de apagar.")
        db.delete(c)
        db.commit()
        return {"ok": True}

    # ---- clientes ----
    def customer_rows(
        db: Session, segment: str | None, q: str | None, opt_in: bool | None
    ) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        notes = {n.cpf: n for n in db.scalars(select(CustomerNote))}
        rows = [
            customer_out(c, notes.get(c.cpf), now) for c in build_customers(all_orders(db)).values()
        ]
        if segment:
            rows = [r for r in rows if segment in r["segments"] or segment in r["tags"]]
        if opt_in is not None:
            rows = [r for r in rows if r["opt_in"] is opt_in]
        if q:
            needle = q.strip().lower()
            num = digits(needle)
            rows = [
                r
                for r in rows
                if needle in r["name"].lower()
                or needle in r["email"].lower()
                or (len(num) >= 3 and (num in r["cpf"] or num in digits(r["phone"])))
            ]
        rows.sort(key=lambda r: (Decimal(r["spent"]), r["last_at"] or ""), reverse=True)
        return rows

    @router.get("/customers", dependencies=[Auth])
    def list_customers(
        db: Db, segment: str | None = None, q: str | None = None, opt_in: bool | None = None
    ) -> dict[str, Any]:
        rows = customer_rows(db, segment, q, opt_in)
        all_rows = customer_rows(db, None, None, None)
        counts: dict[str, int] = defaultdict(int)
        for r in all_rows:
            for s in r["segments"]:
                counts[s] += 1
            if r["opt_in"]:
                counts["opt_in"] += 1
        tags = sorted({t for r in all_rows for t in r["tags"]})
        return {"total": len(rows), "customers": rows, "counts": dict(counts), "tags": tags}

    @router.get("/customers.csv", dependencies=[Auth])
    def customers_csv(
        db: Db, segment: str | None = None, q: str | None = None, opt_in: bool | None = None
    ) -> StreamingResponse:
        rows = customer_rows(db, segment, q, opt_in)
        return csv_response(
            "clientes-worldoss.csv",
            [
                "nome",
                "email",
                "telefone",
                "cidade",
                "aceita_promocoes",
                "pedidos_pagos",
                "pecas",
                "total_gasto",
                "ultimo_pedido",
                "segmentos",
                "etiquetas",
            ],
            [
                [
                    r["name"],
                    r["email"],
                    r["phone"],
                    r["city"],
                    "sim" if r["opt_in"] else "não",
                    r["paid_orders"],
                    r["pieces"],
                    r["spent"].replace(".", ","),
                    (r["last_at"] or "")[:10],
                    ", ".join(r["segments"]),
                    ", ".join(r["tags"]),
                ]
                for r in rows
            ],
        )

    @router.get("/customers/{cpf}", dependencies=[Auth])
    def get_customer(cpf: str, db: Db) -> dict[str, Any]:
        cpf = digits(cpf)
        orders = all_orders(db)
        c = build_customers(orders).get(cpf)
        if c is None:
            raise HTTPException(404, "Cliente não encontrado.")
        mine = [o for o in orders if o.id in set(c.order_ids)]
        mine.sort(
            key=lambda o: aware(o.created_at) or datetime.min.replace(tzinfo=UTC), reverse=True
        )
        return {
            **customer_out(c, db.get(CustomerNote, cpf), datetime.now(UTC)),
            "orders_list": [order_row(o) for o in mine],
        }

    @router.patch("/customers/{cpf}", dependencies=[Auth])
    def patch_customer(cpf: str, body: CustomerPatch, db: Db) -> dict[str, Any]:
        cpf = digits(cpf)
        if build_customers(all_orders(db)).get(cpf) is None:
            raise HTTPException(404, "Cliente não encontrado.")
        note = db.get(CustomerNote, cpf) or CustomerNote(cpf=cpf, tags=[], note="")
        if body.tags is not None:
            note.tags = sorted({t.strip().lower() for t in body.tags if t.strip()})
        if body.note is not None:
            note.note = body.note
        db.add(note)
        db.commit()
        return get_customer(cpf, db)

    return router
