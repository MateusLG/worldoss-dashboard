import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_order_id() -> str:
    return "WO-" + secrets.token_hex(4).upper()


class Base(DeclarativeBase):
    pass


class Coupon(Base):
    __tablename__ = "coupons"

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # percent | fixed | free_shipping
    value: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0"))
    min_subtotal: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0"))
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Colunas do painel; anuláveis para bancos antigos (ver db.add_missing_columns).
    description: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    starts_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default=new_order_id)
    status: Mapped[str] = mapped_column(String(20), index=True, default="awaiting_payment")
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    discount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    shipping_cost: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    shipping_service: Mapped[dict[str, Any]] = mapped_column(JSON)
    coupon_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    customer: Mapped[dict[str, Any]] = mapped_column(JSON)
    address: Mapped[dict[str, Any]] = mapped_column(JSON)
    payment_method: Mapped[str] = mapped_column(String(20))
    provider_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    payment_data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    coupon_counted: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    # pending | preparing | shipped | delivered (None em pedidos antigos = pending)
    fulfillment: Mapped[str | None] = mapped_column(String(20), nullable=True, default="pending")
    tracking_code: Mapped[str | None] = mapped_column(String(40), nullable=True, default=None)
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)


class CustomerNote(Base):
    """Anotações do CRM. Cliente é identificado pelo CPF (só dígitos)."""

    __tablename__ = "customer_notes"

    cpf: Mapped[str] = mapped_column(String(11), primary_key=True)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class EmailMessage(Base):
    """Fila de e-mails de pós-venda. Um e-mail de cada tipo por pedido (reenvio cria cópia)."""

    __tablename__ = "email_messages"
    __table_args__ = (UniqueConstraint("order_id", "kind", "copy", name="uq_email_order_kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    copy: Mapped[int] = mapped_column(Integer, default=0)
    to: Mapped[str] = mapped_column(String(254))
    subject: Mapped[str] = mapped_column(String(200), default="")
    html: Mapped[str] = mapped_column(Text, default="")
    text: Mapped[str] = mapped_column(Text, default="")
    # queued | sending | sent | failed | skipped
    status: Mapped[str] = mapped_column(String(10), index=True, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    send_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
