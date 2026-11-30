from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

import typer
from sqlalchemy import select
from sqlalchemy.orm import Session

from worldoss.config import get_settings
from worldoss.db import make_engine, make_sessionmaker
from worldoss.models import Coupon, Order

app = typer.Typer(help="Administração do checkout World OSS.", no_args_is_help=True)
coupon_app = typer.Typer(help="Cupons de desconto.", no_args_is_help=True)
app.add_typer(coupon_app, name="coupon")


def session() -> Session:
    return make_sessionmaker(make_engine(get_settings().database_url))()


@app.command("init-db")
def init_db() -> None:
    """Cria as tabelas no banco configurado em DATABASE_URL."""
    session().close()
    typer.echo("Banco pronto.")


@coupon_app.command("add")
def coupon_add(
    code: str,
    percent: Annotated[Decimal | None, typer.Option(help="Desconto em %")] = None,
    fixed: Annotated[Decimal | None, typer.Option(help="Desconto em R$")] = None,
    free_shipping: Annotated[bool, typer.Option("--free-shipping", help="Frete grátis")] = False,
    min_subtotal: Annotated[Decimal, typer.Option("--min", help="Compra mínima em R$")] = Decimal(
        "0"
    ),
    max_uses: Annotated[int | None, typer.Option(help="Limite de usos")] = None,
    expires: Annotated[str | None, typer.Option(help="Validade, AAAA-MM-DD (fim do dia)")] = None,
) -> None:
    """Cria ou substitui um cupom."""
    chosen = [x for x in (percent is not None, fixed is not None, free_shipping) if x]
    if len(chosen) != 1:
        raise typer.BadParameter("Use exatamente um de --percent, --fixed ou --free-shipping.")
    if percent is not None:
        kind, value = "percent", percent
    elif fixed is not None:
        kind, value = "fixed", fixed
    else:
        kind, value = "free_shipping", Decimal("0")
    expires_at = (
        datetime.fromisoformat(expires).replace(hour=23, minute=59, second=59, tzinfo=UTC)
        if expires
        else None
    )
    with session() as s:
        s.merge(
            Coupon(
                code=code.strip().upper(),
                kind=kind,
                value=value,
                min_subtotal=min_subtotal,
                max_uses=max_uses,
                uses=0,
                expires_at=expires_at,
                active=True,
            )
        )
        s.commit()
    typer.echo(f"Cupom {code.upper()} salvo ({kind} {value}).")


@coupon_app.command("disable")
def coupon_disable(code: str) -> None:
    """Desativa um cupom."""
    with session() as s:
        coupon = s.get(Coupon, code.strip().upper())
        if coupon is None:
            raise typer.BadParameter("Cupom não encontrado.")
        coupon.active = False
        s.commit()
    typer.echo(f"Cupom {code.upper()} desativado.")


@coupon_app.command("list")
def coupon_list() -> None:
    """Lista os cupons."""
    with session() as s:
        for c in s.scalars(select(Coupon).order_by(Coupon.code)):
            limit = f"{c.uses}/{c.max_uses}" if c.max_uses is not None else f"{c.uses}/∞"
            exp = c.expires_at.date().isoformat() if c.expires_at else "sem validade"
            state = "ativo" if c.active else "inativo"
            typer.echo(f"{c.code:<14} {c.kind:<14} {c.value:>8} usos {limit:<8} {exp:<12} {state}")


@app.command("orders")
def orders(status: Annotated[str | None, typer.Option(help="Filtrar por status")] = None) -> None:
    """Lista os pedidos mais recentes."""
    with session() as s:
        q = select(Order).order_by(Order.created_at.desc()).limit(50)
        if status:
            q = q.where(Order.status == status)
        for o in s.scalars(q):
            items = ", ".join(
                f"{i['qty']}x {i['name']} {i['fit']}/{i['size']} R$ {i['unit_price']}"
                for i in o.items
            )
            typer.echo(
                f"{o.id}  {o.created_at:%d/%m %H:%M}  {o.status:<17} R$ {o.total:>8}  "
                f"{o.payment_method:<6} {o.customer.get('name', '')} — {items}"
            )


@app.command("emails")
def emails() -> None:
    """Envia agora os e-mails pendentes da fila (útil em cron se EMAIL_WORKER=false)."""
    from worldoss.config import get_settings
    from worldoss.db import make_engine, make_sessionmaker
    from worldoss.emails import get_sender, process_outbox

    settings = get_settings()
    sessions = make_sessionmaker(make_engine(settings.database_url))
    sent = process_outbox(sessions, get_sender(settings), settings, limit=200)
    typer.echo(f"{sent} e-mail(s) enviado(s).")


@app.command("serve")
def serve(
    host: str = "127.0.0.1",
    port: int = 8081,
    workers: int = 1,
) -> None:
    """Sobe a API (e o site, se SITE_DIR estiver definido)."""
    import uvicorn

    uvicorn.run("worldoss.main:app", host=host, port=port, workers=workers, proxy_headers=True)
