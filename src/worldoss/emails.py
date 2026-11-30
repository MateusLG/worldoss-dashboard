"""E-mails de pós-venda: modelos, fila (tabela email_messages) e envio por SMTP."""

import asyncio
import logging
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr, make_msgid, parseaddr
from html import escape
from typing import Any, Protocol

from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from worldoss.config import Settings
from worldoss.models import EmailMessage, Order
from worldoss.shipping import is_hand_delivery

log = logging.getLogger("worldoss.emails")

MAX_ATTEMPTS = 5
FOLLOWUP_DAYS = 7
CORREIOS_URL = "https://rastreamento.correios.com.br/app/index.php"
FIT = {"M": "Masculino", "F": "Feminino"}

# Em que situação cada e-mail ainda faz sentido. Conferido de novo na hora do envio:
# um lembrete de Pix expirado não sai se o cliente pagou nesse meio-tempo.
STILL_VALID: dict[str, Callable[[Order], bool]] = {
    "received": lambda o: o.status == "awaiting_payment",
    "paid": lambda o: o.status == "paid",
    "shipped": lambda o: (
        o.status == "paid" and (bool(o.tracking_code) or is_hand_delivery(o.shipping_service))
    ),
    "delivered": lambda o: o.status == "paid" and o.fulfillment == "delivered",
    "followup": lambda o: o.status == "paid" and o.fulfillment == "delivered",
    "expired": lambda o: o.status == "expired" and o.payment_method != "card",
}
KIND_LABEL = {
    "received": "Pedido recebido",
    "paid": "Pagamento confirmado",
    "shipped": "Pedido enviado",
    "delivered": "Pedido entregue",
    "followup": "Como ficou o tamanho",
    "expired": "Pagamento expirado",
}


def brl(v: Decimal | str) -> str:
    s = f"{Decimal(v):,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


# ---------- modelos ----------

INK, PAPER, CARD, MUTE, LINE, CLAY = (
    "#0b0b0b",
    "#f3eee6",
    "#ffffff",
    "#6d6861",
    "#e4ddd2",
    "#c75b2c",
)
FONT = "'Helvetica Neue',Helvetica,Arial,sans-serif"


@dataclass(frozen=True)
class Rendered:
    subject: str
    html: str
    text: str


class Ctx:
    """Dados do pedido já formatados para os modelos."""

    def __init__(self, o: Order, settings: Settings) -> None:
        self.o = o
        self.base = settings.public_base_url.rstrip("/")
        self.first = escape(str(o.customer.get("name", "")).split(" ")[0] or "atleta")
        self.order_url = f"{self.base}/pedido.html?id={o.id}"
        self.wa = settings.support_whatsapp
        self.wa_pretty = format_phone(settings.support_whatsapp)
        self.ig = settings.instagram
        self.ship_name = escape(str(o.shipping_service.get("name", "Correios")))
        self.ship_days = int(o.shipping_service.get("days", 0) or 0)
        self.hand = is_hand_delivery(o.shipping_service)

    def wa_link(self, msg: str) -> str:
        from urllib.parse import quote

        return f"https://wa.me/{self.wa}?text={quote(msg)}"


def format_phone(digits: str) -> str:
    d = digits[2:] if digits.startswith("55") and len(digits) > 11 else digits
    if len(d) == 11:
        return f"({d[:2]}) {d[2:7]}-{d[7:]}"
    return d


def button(href: str, label: str) -> str:
    return (
        f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:24px 0 8px">'
        f'<tr><td style="background:{INK};border-radius:4px">'
        f'<a href="{escape(href)}" style="display:inline-block;padding:14px 26px;font:700 14px {FONT};'
        f'letter-spacing:.08em;text-transform:uppercase;color:#ffffff;text-decoration:none">{label}</a>'
        f"</td></tr></table>"
    )


def h1(t: str) -> str:
    return (
        f'<h1 style="margin:0 0 12px;font:800 italic 30px/1.05 {FONT};text-transform:uppercase;'
        f'letter-spacing:-.01em;color:{INK}">{t}</h1>'
    )


def p(t: str, muted: bool = False) -> str:
    color = MUTE if muted else "#2b2824"
    return f'<p style="margin:0 0 14px;font:400 15px/1.6 {FONT};color:{color}">{t}</p>'


def h2(t: str) -> str:
    return (
        f'<h2 style="margin:28px 0 10px;font:700 12px {FONT};letter-spacing:.16em;'
        f'text-transform:uppercase;color:{MUTE}">{t}</h2>'
    )


def codebox(code: str, big: bool = False) -> str:
    size = "22px" if big else "13px"
    return (
        f'<div style="margin:6px 0 4px;padding:14px 16px;background:{PAPER};border:1px dashed #cfc6b8;'
        f"border-radius:4px;font:700 {size}/1.4 'SFMono-Regular',Menlo,Consolas,monospace;"
        f'color:{INK};word-break:break-all;letter-spacing:{".08em" if big else "0"}">{escape(code)}</div>'
    )


def timeline(step: int, hand: bool = False) -> str:
    """0 pago · 1 separando · 2 enviado · 3 entregue."""
    names = ["Pago", "Separando", "Saiu para entrega" if hand else "Enviado", "Entregue"]
    cells = []
    for i, n in enumerate(names):
        done = i <= step
        dot = INK if done else "#d6cec2"
        tc = INK if done else MUTE
        cells.append(
            f'<td align="center" style="padding:14px 4px 12px;width:25%">'
            f'<div style="width:12px;height:12px;border-radius:6px;background:{dot};margin:0 auto 8px"></div>'
            f'<span style="font:{"700" if i == step else "400"} 12px {FONT};color:{tc}">{n}</span></td>'
        )
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="margin:14px 0 18px;background:{PAPER};border-radius:4px"><tr>{"".join(cells)}</tr></table>'
    )


def items_table(c: Ctx) -> str:
    rows = []
    for i in c.o.items:
        img = f"{c.base}/assets/img/email/{i['product']}.jpg"
        total = Decimal(i["unit_price"]) * int(i["qty"])
        rows.append(
            f'<tr><td style="padding:10px 0;border-bottom:1px solid {LINE};width:64px">'
            f'<img src="{escape(img)}" width="56" height="70" alt="" style="display:block;border-radius:3px;background:{PAPER}"></td>'
            f'<td style="padding:10px 12px;border-bottom:1px solid {LINE};font:400 14px/1.4 {FONT};color:{INK}">'
            f'<b>{escape(i["name"])}</b><br><span style="color:{MUTE};font-size:13px">'
            f"{FIT.get(i['fit'], i['fit'])} · {escape(i['size'])} · {i['qty']} un.</span></td>"
            f'<td align="right" style="padding:10px 0;border-bottom:1px solid {LINE};font:400 14px {FONT};color:{INK};white-space:nowrap">{brl(total)}</td></tr>'
        )
    o = c.o

    def line(label: str, value: str, bold: bool = False) -> str:
        w = "700" if bold else "400"
        size = "16px" if bold else "14px"
        return (
            f'<tr><td colspan="2" style="padding:6px 0;font:{w} {size} {FONT};color:{INK if bold else MUTE}">{label}</td>'
            f'<td align="right" style="padding:6px 0;font:{w} {size} {FONT};color:{INK};white-space:nowrap">{value}</td></tr>'
        )

    totals = line("Subtotal", brl(o.subtotal))
    if o.discount:
        totals += line(f"Cupom {escape(o.coupon_code or '')}", "&minus; " + brl(o.discount))
    totals += line(
        f"Frete · {c.ship_name}", "Grátis" if not o.shipping_cost else brl(o.shipping_cost)
    )
    totals += line("Total", brl(o.total), bold=True)
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(rows)}'
        f'<tr><td colspan="3" style="height:8px"></td></tr>{totals}</table>'
    )


def address_block(o: Order) -> str:
    a = o.address
    comp = f" {a.get('complement')}" if a.get("complement") else ""
    return p(
        f"{escape(str(o.customer.get('name', '')))}<br>"
        f"{escape(a.get('street', ''))}, {escape(a.get('number', ''))}{escape(comp)}<br>"
        f"{escape(a.get('district', ''))} · {escape(a.get('city', ''))}/{escape(a.get('state', ''))}<br>"
        f"CEP {escape(a.get('cep', ''))}"
    )


def help_block(c: Ctx) -> str:
    link = c.wa_link(f"Olá! Tenho uma dúvida sobre o pedido {c.o.id}.")
    return h2("Precisa de ajuda?") + p(
        f'É só responder este e-mail ou chamar no <a href="{escape(link)}" style="color:{INK}">'
        f"WhatsApp {c.wa_pretty}</a> com o número do pedido."
    )


def layout(c: Ctx, preheader: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>World OSS</title></head>
<body style="margin:0;padding:0;background:{PAPER}">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{escape(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PAPER}"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px">
<tr><td style="background:{INK};padding:22px 28px;border-radius:6px 6px 0 0">
<a href="{escape(c.base)}/"><img src="{escape(c.base)}/assets/img/email/logo.png" width="140" height="40" alt="World OSS" style="display:block;border:0;height:auto"></a></td></tr>
<tr><td style="background:{CARD};padding:32px 28px 28px;border-radius:0 0 6px 6px">{body}</td></tr>
<tr><td style="padding:20px 8px;font:400 12px/1.6 {FONT};color:{MUTE};text-align:center">
World OSS · Brasília, DF<br>
<a href="{escape(c.wa_link("Olá!"))}" style="color:{MUTE}">WhatsApp {c.wa_pretty}</a> ·
<a href="https://instagram.com/{escape(c.ig)}" style="color:{MUTE}">@{escape(c.ig)}</a><br>
Você recebeu este e-mail porque fez o pedido {escape(c.o.id)} na loja World OSS.</td></tr>
</table></td></tr></table></body></html>"""


def render(kind: str, o: Order, settings: Settings) -> Rendered:
    c = Ctx(o, settings)
    fn = {
        "received": _received,
        "paid": _paid,
        "shipped": _shipped,
        "delivered": _delivered,
        "followup": _followup,
        "expired": _expired,
    }[kind]
    subject, pre, body, text = fn(c)
    footer = (
        f"\n\nPrecisa de ajuda? Responda este e-mail ou chame no WhatsApp {c.wa_pretty}.\n"
        f"Acompanhe o pedido: {c.order_url}\n\nWorld OSS · Brasília, DF · @{c.ig}"
    )
    return Rendered(subject, layout(c, pre, body), text + footer)


def _received(c: Ctx) -> tuple[str, str, str, str]:
    o, pay = c.o, c.o.payment_data or {}
    if o.payment_method == "pix":
        code = str(pay.get("pix_qr_code", ""))
        how = (
            p(
                "Para garantir sua peça, pague o Pix. A confirmação é automática e você recebe outro e-mail na hora."
            )
            + (h2("Pix copia e cola") + codebox(code) if code else "")
            + p(
                "No app do banco, escolha <b>Pix copia e cola</b> e cole o código. O código vale por 24 horas.",
                muted=True,
            )
        )
        text_how = f"Pix copia e cola (vale 24 horas):\n{code}\n" if code else ""
        cta = "Ver QR Code e pagar"
    else:
        line = str(pay.get("digitable_line", ""))
        url = str(pay.get("ticket_url", ""))
        how = (
            p(
                "Seu boleto está pronto. Ele vence em 3 dias, e a compensação leva até 2 dias úteis depois do pagamento."
            )
            + (h2("Linha digitável") + codebox(line) if line else "")
            + (button(url, "Abrir boleto") if url else "")
        )
        text_how = (f"Linha digitável:\n{line}\n" if line else "") + (
            f"Boleto: {url}\n" if url else ""
        )
        cta = "Ver meu pedido"
    body = (
        h1(f"Falta pouco, {c.first}.")
        + p(f"Recebemos o pedido <b>{o.id}</b>. Ele fica reservado enquanto o pagamento não vence.")
        + how
        + button(c.order_url, cta)
        + h2("Seu pedido")
        + items_table(c)
        + help_block(c)
    )
    text = (
        f"Falta pouco, {c.first}.\n\nRecebemos o pedido {o.id}. Ele fica reservado enquanto o pagamento não vence.\n\n"
        f"{text_how}\nTotal: {brl(o.total)}\nVer o pedido: {c.order_url}"
    )
    subject = f"Pedido {o.id} reservado: falta o {'Pix' if o.payment_method == 'pix' else 'boleto'}"
    return subject, "Seu pedido está reservado. Pague para garantir sua peça.", body, text


def _paid(c: Ctx) -> tuple[str, str, str, str]:
    o = c.o
    if c.hand:
        intro = "Agora a gente separa sua peça e confere o tamanho."
        prazo = (
            "Você escolheu <b>entrega em mãos</b>: a gente chama no WhatsApp para combinar dia e local. "
            "Você recebe outro e-mail quando a peça sair para entrega."
        )
        prazo_txt = "Entrega em mãos: a gente chama no WhatsApp para combinar dia e local."
        antes = "antes da entrega"
    else:
        intro = "Agora a gente separa sua peça, confere o tamanho e posta."
        dias = (
            f"Depois de postado, o {c.ship_name} leva até <b>{c.ship_days} dias úteis</b> para chegar. "
            if c.ship_days
            else ""
        )
        prazo = dias + "O código de rastreio chega por e-mail no dia da postagem."
        prazo_txt = "O código de rastreio chega por e-mail no dia da postagem."
        antes = "antes da postagem"
    body = (
        h1(f"Valeu, {c.first}. Pagamento confirmado.")
        + p(f"Seu pedido <b>{o.id}</b> está confirmado. {intro}")
        + timeline(0, c.hand)
        + p(prazo, muted=True)
        + h2("Resumo")
        + items_table(c)
        + h2("Endereço informado" if c.hand else "Endereço de entrega")
        + address_block(o)
        + p(
            f"Algo errado no tamanho ou no endereço? Avise <b>{antes}</b> respondendo este e-mail "
            "que a gente corrige.",
            muted=True,
        )
        + button(c.order_url, "Acompanhar pedido")
        + help_block(c)
    )
    lines = "\n".join(
        f"- {i['qty']}x {i['name']} · {FIT.get(i['fit'], i['fit'])} {i['size']}" for i in o.items
    )
    text = (
        f"Valeu, {c.first}. Pagamento confirmado.\n\nPedido {o.id}\n{lines}\nTotal: {brl(o.total)}\n\n"
        f"{intro} {prazo_txt}\n"
        f"Algo errado no tamanho ou no endereço? Avise {antes} respondendo este e-mail."
    )
    return (
        f"Pagamento confirmado · pedido {o.id}",
        "Agora a gente separa e posta sua peça.",
        body,
        text,
    )


def _shipped(c: Ctx) -> tuple[str, str, str, str]:
    if c.hand:
        return _out_for_hand_delivery(c)
    o = c.o
    code = o.tracking_code or ""
    prazo = (
        f"O prazo do {c.ship_name} é de até {c.ship_days} dias úteis a partir de hoje."
        if c.ship_days
        else ""
    )
    body = (
        h1(f"{c.first}, seu pedido está a caminho.")
        + p(f"Postamos o pedido <b>{o.id}</b> nos Correios. {prazo}")
        + timeline(2)
        + h2("Código de rastreio")
        + codebox(code, big=True)
        + button(CORREIOS_URL, "Rastrear nos Correios")
        + p(
            "No site dos Correios, cole o código acima. A primeira movimentação pode levar até 1 dia útil para aparecer.",
            muted=True,
        )
        + h2("Vai entregar em")
        + address_block(o)
        + p(
            "Se ninguém puder receber, os Correios deixam um aviso e a encomenda fica na agência mais próxima. "
            "Fique de olho no rastreio.",
            muted=True,
        )
        + help_block(c)
    )
    text = (
        f"{c.first}, seu pedido está a caminho.\n\nPedido {o.id} postado nos Correios. {prazo}\n\n"
        f"Código de rastreio: {code}\nRastreie em {CORREIOS_URL}\n"
        "A primeira movimentação pode levar até 1 dia útil para aparecer."
    )
    return f"Seu pedido foi enviado · rastreio {code}", f"Código de rastreio: {code}", body, text


def _out_for_hand_delivery(c: Ctx) -> tuple[str, str, str, str]:
    o = c.o
    combine = c.wa_link(f"Oi! Sobre a entrega em mãos do pedido {o.id}:")
    body = (
        h1(f"{c.first}, sua peça está pronta.")
        + p(f"O pedido <b>{o.id}</b> está separado e sai para <b>entrega em mãos</b>.")
        + timeline(2, hand=True)
        + p(
            "Se a gente ainda não combinou dia e local, responda este e-mail ou chame no WhatsApp "
            "com o melhor horário e lugar para você."
        )
        + button(combine, "Combinar no WhatsApp")
        + h2("Endereço informado")
        + address_block(o)
        + help_block(c)
    )
    text = (
        f"{c.first}, sua peça está pronta.\n\nO pedido {o.id} sai para entrega em mãos.\n"
        f"Combine dia e local respondendo este e-mail ou no WhatsApp: {combine}"
    )
    return (
        f"Pedido {o.id} pronto: vamos combinar a entrega",
        "Sua peça está pronta para entrega em mãos.",
        body,
        text,
    )


def _delivered(c: Ctx) -> tuple[str, str, str, str]:
    o = c.o
    troca = c.wa_link(f"Olá! Recebi o pedido {o.id} e quero trocar o tamanho.")
    body = (
        h1(f"Chegou, {c.first}. Bom treino.")
        + p(f"O pedido <b>{o.id}</b> foi entregue. Esperamos que a peça já esteja no tatame.")
        + timeline(3, c.hand)
        + h2("Para a estampa durar")
        + p(
            "• Lave do avesso, à mão ou na máquina em ciclo delicado, com água fria.<br>"
            "• Não use alvejante nem amaciante.<br>"
            "• Seque à sombra. Nada de secadora nem ferro sobre a estampa."
        )
        + h2("Não serviu?")
        + p(
            f'Fale com a gente pelo <a href="{escape(troca)}" style="color:{INK}">WhatsApp</a> ou responda este e-mail '
            "com o número do pedido que a gente resolve a troca de tamanho."
        )
        + p(
            "Você também tem <b>7 dias a partir do recebimento</b> para desistir da compra, com reembolso integral, "
            "como garante o Código de Defesa do Consumidor (art. 49).",
            muted=True,
        )
        + h2("Mostra pra gente")
        + p(
            f'Treinou com ela? Marca a <a href="https://instagram.com/{escape(c.ig)}" style="color:{INK}">@{escape(c.ig)}</a>. '
            "A gente adora ver a World OSS no tatame. Oss."
        )
    )
    text = (
        f"Chegou, {c.first}. Bom treino.\n\nPedido {o.id} entregue.\n\n"
        "Para a estampa durar: lave do avesso com água fria, sem alvejante nem amaciante, e seque à sombra.\n\n"
        f"Não serviu? Fale no WhatsApp ({troca}) ou responda este e-mail para trocar o tamanho.\n"
        "Você tem 7 dias a partir do recebimento para desistir da compra, com reembolso integral (CDC, art. 49)."
    )
    return (
        f"Pedido {o.id} entregue: bom treino",
        "Como cuidar da peça e como trocar, se precisar.",
        body,
        text,
    )


def _followup(c: Ctx) -> tuple[str, str, str, str]:
    o = c.o
    sizes = ", ".join(
        f"{i['name'].replace('Rash Guard ', '')} {FIT.get(i['fit'], '')} {i['size']}"
        for i in o.items
    )
    body = (
        h1(f"{c.first}, como ficou?")
        + p(
            f"Faz uma semana que seu pedido chegou ({escape(sizes)}). Queremos saber como foi nos primeiros treinos."
        )
        + p(
            "O tamanho ficou certo? A peça subiu no rola? A estampa aguentou a lavagem? "
            "Responda este e-mail com uma linha. A gente lê tudo e usa para ajustar o próximo lote."
        )
        + p("Se algo não ficou bom, conta também. A gente resolve.", muted=True)
        + help_block(c)
    )
    text = (
        f"{c.first}, como ficou?\n\nFaz uma semana que seu pedido chegou ({sizes}).\n"
        "O tamanho ficou certo? Responda este e-mail com uma linha. A gente lê tudo e usa para ajustar o próximo lote."
    )
    return "O tamanho ficou certo?", "Uma linha sua ajuda a ajustar o próximo lote.", body, text


def _expired(c: Ctx) -> tuple[str, str, str, str]:
    o = c.o
    kind = "Pix" if o.payment_method == "pix" else "boleto"
    slug = o.items[0]["product"] if o.items else ""
    url = f"{c.base}/produto.html?p={slug}" if slug else f"{c.base}/"
    body = (
        h1(f"{c.first}, o {kind} venceu.")
        + p(
            f"O pagamento do pedido <b>{o.id}</b> não foi concluído e a reserva acabou. "
            "Nada foi cobrado. Se ainda quiser a peça, é só fazer o pedido de novo."
        )
        + items_table(c)
        + button(url, "Fazer o pedido de novo")
        + p("Teve algum problema para pagar? Responda este e-mail que a gente ajuda.", muted=True)
    )
    text = (
        f"{c.first}, o {kind} do pedido {o.id} venceu e a reserva acabou. Nada foi cobrado.\n"
        f"Se ainda quiser a peça: {url}\nTeve algum problema para pagar? Responda este e-mail."
    )
    return (
        f"O {kind} do pedido {o.id} venceu",
        "Nada foi cobrado. Ainda dá tempo de garantir.",
        body,
        text,
    )


# ---------- fila ----------


def enqueue(
    db: Session, order: Order, kind: str, delay: timedelta = timedelta(0)
) -> EmailMessage | None:
    """Agenda um e-mail. Não duplica: cada tipo sai uma vez por pedido."""
    to = str(order.customer.get("email", "")).strip()
    if not to or kind not in STILL_VALID:
        return None
    exists = db.scalars(
        select(EmailMessage.id).where(EmailMessage.order_id == order.id, EmailMessage.kind == kind)
    ).first()
    if exists is not None:
        return None
    msg = EmailMessage(
        order_id=order.id, kind=kind, copy=0, to=to, send_after=datetime.now(UTC) + delay
    )
    db.add(msg)
    return msg


def resend(db: Session, original: EmailMessage) -> EmailMessage:
    n = db.scalar(
        select(func.max(EmailMessage.copy)).where(
            EmailMessage.order_id == original.order_id, EmailMessage.kind == original.kind
        )
    )
    msg = EmailMessage(
        order_id=original.order_id, kind=original.kind, copy=(n or 0) + 1, to=original.to
    )
    db.add(msg)
    return msg


def on_status_change(db: Session, order: Order, old: str | None) -> None:
    if order.status == old:
        return
    if order.status == "paid":
        enqueue(db, order, "paid")
    elif order.status == "awaiting_payment" and order.payment_method in {"pix", "boleto"}:
        enqueue(db, order, "received")
    elif order.status == "expired" and old == "awaiting_payment":
        enqueue(db, order, "expired")


def on_fulfillment_change(db: Session, order: Order, old: str | None) -> None:
    if order.fulfillment == old:
        return
    if order.fulfillment == "shipped" and (
        order.tracking_code or is_hand_delivery(order.shipping_service)
    ):
        enqueue(db, order, "shipped")
    elif order.fulfillment == "delivered":
        enqueue(db, order, "delivered")
        enqueue(db, order, "followup", delay=timedelta(days=FOLLOWUP_DAYS))


# ---------- envio ----------


class Sender(Protocol):
    def send(self, to: str, r: Rendered) -> None: ...


class ConsoleSender:
    """Não envia: o e-mail fica gravado na fila e visível no painel."""

    def send(self, to: str, r: Rendered) -> None:
        log.info("e-mail (console) para %s: %s", to, r.subject)


class SmtpSender:
    def __init__(self, settings: Settings) -> None:
        if not settings.smtp_host or not settings.email_from:
            raise ValueError("Defina SMTP_HOST e EMAIL_FROM para enviar e-mails.")
        self.s = settings

    def send(self, to: str, r: Rendered) -> None:
        s = self.s
        msg = MimeMessage()
        name, addr = parseaddr(s.email_from)
        msg["From"] = formataddr((name or "World OSS", addr))
        msg["To"] = to
        msg["Subject"] = r.subject
        msg["Message-ID"] = make_msgid(domain=addr.split("@")[-1] if "@" in addr else None)
        if s.email_reply_to:
            msg["Reply-To"] = s.email_reply_to
        msg.set_content(r.text)
        msg.add_alternative(r.html, subtype="html")
        ctx = ssl.create_default_context()
        if s.smtp_port == 465:
            with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ctx, timeout=20) as smtp:
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
            return
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            if s.smtp_starttls:
                smtp.starttls(context=ctx)
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)


def get_sender(settings: Settings) -> Sender:
    return SmtpSender(settings) if settings.email_provider == "smtp" else ConsoleSender()


def backoff(attempts: int) -> timedelta:
    return timedelta(minutes=min(60, 2**attempts))


def process_outbox(
    sessions: sessionmaker[Session], sender: Sender, settings: Settings, limit: int = 20
) -> int:
    """Envia o que está na fila e venceu. Devolve quantos saíram. Seguro com vários processos."""
    now = datetime.now(UTC)
    sent = 0
    with sessions() as db:
        due = list(
            db.scalars(
                select(EmailMessage.id)
                .where(EmailMessage.status == "queued", EmailMessage.send_after <= now)
                .order_by(EmailMessage.id)
                .limit(limit)
            )
        )
    for msg_id in due:
        with sessions() as db:
            # Reserva a mensagem; se outro processo pegou antes, pula.
            result: CursorResult[Any] = db.execute(  # type: ignore[assignment]
                update(EmailMessage)
                .where(EmailMessage.id == msg_id, EmailMessage.status == "queued")
                .values(status="sending")
            )
            claimed = result.rowcount
            db.commit()
            if not claimed:
                continue
            msg = db.get(EmailMessage, msg_id)
            order = db.get(Order, msg.order_id) if msg else None
            if msg is None:
                continue
            if order is None or not STILL_VALID[msg.kind](order):
                msg.status = "skipped"
                msg.error = "Não se aplica mais à situação do pedido."
                db.commit()
                continue
            r = render(msg.kind, order, settings)
            msg.subject, msg.html, msg.text = r.subject, r.html, r.text
            msg.attempts += 1
            try:
                sender.send(msg.to, r)
            except Exception as e:  # falha de rede/SMTP: tenta de novo mais tarde
                log.warning("falha ao enviar e-mail %s: %s", msg.id, e)
                msg.error = str(e)[:500]
                if msg.attempts >= MAX_ATTEMPTS:
                    msg.status = "failed"
                else:
                    msg.status = "queued"
                    msg.send_after = datetime.now(UTC) + backoff(msg.attempts)
                db.commit()
                continue
            msg.status = "sent"
            msg.error = None
            msg.sent_at = datetime.now(UTC)
            db.commit()
            sent += 1
    return sent


async def worker(sessions: sessionmaker[Session], settings: Settings) -> None:
    sender = get_sender(settings)
    while True:
        try:
            await asyncio.to_thread(process_outbox, sessions, sender, settings)
        except Exception:
            log.exception("erro no processamento da fila de e-mails")
        await asyncio.sleep(settings.email_worker_interval)


def email_out(m: EmailMessage) -> dict[str, Any]:
    return {
        "id": m.id,
        "order_id": m.order_id,
        "kind": m.kind,
        "label": KIND_LABEL.get(m.kind, m.kind),
        "copy": m.copy,
        "to": m.to,
        "subject": m.subject,
        "status": m.status,
        "attempts": m.attempts,
        "error": m.error,
        "send_after": _iso(m.send_after),
        "sent_at": _iso(m.sent_at),
        "created_at": _iso(m.created_at),
    }


def _iso(d: datetime | None) -> str | None:
    if d is None:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).isoformat()
