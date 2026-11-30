from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./worldoss.db"
    public_base_url: str = "http://localhost:8080"
    site_dir: Path | None = None
    # Painel /admin servido de outra pasta (repositório do dashboard). Vazio = usa SITE_DIR/admin.
    admin_dir: Path | None = None

    origin_cep: str = "70040010"

    shipping_provider: Literal["fake", "melhorenvio"] = "fake"
    melhorenvio_token: str = ""
    melhorenvio_sandbox: bool = True
    melhorenvio_user_agent: str = "World OSS Checkout (contato@worldoss.com.br)"

    # Entrega em mãos: aparece no checkout só para os CEPs listados (padrão: Distrito Federal).
    hand_delivery: bool = True
    hand_delivery_price: Decimal = Decimal("0")
    hand_delivery_ceps: str = "70000000-72799999,73000000-73699999"
    hand_delivery_note: str = "Brasília e DF · dia e local combinados pelo WhatsApp"

    payment_provider: Literal["fake", "mercadopago"] = "fake"
    mp_access_token: str = ""
    mp_public_key: str = ""
    mp_webhook_secret: str = ""
    mp_statement_descriptor: str = "WORLDOSS"

    # Painel /admin. Sem senha definida, o painel fica desligado.
    admin_password: str = ""
    admin_session_hours: int = 12

    # E-mails de pós-venda. console = registra e mostra no painel, sem enviar.
    email_provider: Literal["console", "smtp"] = "console"
    email_from: str = ""  # ex.: World OSS <pedidos@seudominio>; obrigatório no smtp
    email_reply_to: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    # Liga o envio automático dentro do servidor (desligado nos testes).
    email_worker: bool = False
    email_worker_interval: int = 30
    support_whatsapp: str = "5561981899325"
    instagram: str = "world.oss.br"


@lru_cache
def get_settings() -> Settings:
    return Settings()
