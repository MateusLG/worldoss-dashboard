# World OSS · Dashboard e API

Backend da loja da World OSS e painel de administração. Cuida do checkout (frete, cupons e pagamento), dos e-mails de pós-venda e do painel `/admin`, onde a loja gerencia pedidos, clientes e promoções.

O site que o cliente vê fica em [worldoss-site](https://github.com/MateusLG/worldoss-site).

## O que tem

**API** (`src/worldoss/`, FastAPI + SQLAlchemy)
- Frete pelo Melhor Envio (PAC e SEDEX), mais entrega em mãos para as faixas de CEP configuradas.
- Cupons de porcentagem, valor fixo ou frete grátis, com compra mínima, limite de usos e período de validade.
- Pagamento por Pix, cartão ou boleto via Mercado Pago, com confirmação por webhook.
- E-mails de pós-venda automáticos:
  - pedido reservado;
  - pagamento confirmado;
  - pedido enviado com o rastreio, ou "saiu para entrega" na entrega em mãos;
  - entregue, com cuidados com a peça e informações de troca;
  - acompanhamento 7 dias depois da entrega;
  - Pix ou boleto vencido.

  Ficam numa fila com novas tentativas e cada tipo sai uma vez por pedido.

**Painel** (`admin/`, HTML/CSS/JS puros)
- Visão geral: receita, pedidos, ticket médio, conversão, vendas por produto, tamanho, cupom, forma de pagamento e estado, pedidos para despachar e e-mails.
- Pedidos: busca, filtros, exportação CSV, etapas de envio, rastreio, anotações e WhatsApp com mensagem pronta.
- Clientes (CRM): segmentos automáticos (novos, recorrentes, VIP, não finalizaram, inativos), etiquetas, anotações e quem aceitou receber promoções.
- Cupons e promoções: criação a partir de modelos, agendamento e quanto cada cupom gerou e custou.

## Como rodar

Requer [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/MateusLG/worldoss-dashboard
git clone https://github.com/MateusLG/worldoss-site      # o site, servido pela API em dev
cd worldoss-dashboard
cp .env.example .env
# defina ADMIN_PASSWORD no .env para ligar o painel
uv run worldoss serve --port 8080
```

- Loja: http://localhost:8080
- Painel: http://localhost:8080/admin/

Sem credenciais, frete, pagamento e e-mail rodam em modo de simulação. No painel, os e-mails aparecem como "Registrado (teste)".

## Configuração

Tudo fica no `.env`; o `.env.example` explica cada variável. As principais:

| Variável | Para quê |
|---|---|
| `DATABASE_URL` | SQLite em dev; Postgres em produção |
| `SITE_DIR` / `ADMIN_DIR` | Pastas do site e do painel servidas pela API (em produção, quem serve é o nginx) |
| `SHIPPING_PROVIDER`, `MELHORENVIO_*` | Cotação real de frete |
| `PAYMENT_PROVIDER`, `MP_*` | Cobrança real pelo Mercado Pago |
| `ADMIN_PASSWORD` | Senha do painel. Sem ela, o painel fica desligado |
| `EMAIL_PROVIDER`, `SMTP_*`, `EMAIL_FROM` | Envio real dos e-mails de pós-venda |
| `HAND_DELIVERY_*` | Região, preço e texto da entrega em mãos |

## Linha de comando

```sh
uv run worldoss coupon add BLACKOSS --percent 20 --max-uses 50
uv run worldoss coupon list
uv run worldoss orders --status paid
uv run worldoss emails      # envia a fila agora (para cron, com EMAIL_WORKER=false)
```

## Testes

```sh
uv run pytest
uv run ruff check src tests
uv run mypy src
```
