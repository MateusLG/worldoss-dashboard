from typing import Literal

from pydantic import BaseModel, EmailStr, Field

from worldoss.catalog import CartItem


class QuoteIn(BaseModel):
    cep: str
    items: list[CartItem] = Field(min_length=1)


class CouponIn(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    items: list[CartItem] = Field(min_length=1)
    cep: str | None = None
    shipping_service_id: int | None = None


class CustomerIn(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    email: EmailStr
    cpf: str
    phone: str = Field(min_length=10, max_length=20)
    marketing_opt_in: bool = False


class AddressIn(BaseModel):
    cep: str
    street: str = Field(min_length=2, max_length=120)
    number: str = Field(max_length=20, default="")
    complement: str = Field(max_length=80, default="")
    district: str = Field(min_length=2, max_length=80)
    city: str = Field(min_length=2, max_length=80)
    state: str = Field(pattern=r"^[A-Za-z]{2}$")


class PaymentIn(BaseModel):
    method: Literal["pix", "boleto", "card"]
    card_token: str | None = None
    payment_method_id: str | None = None
    payment_type: Literal["credit_card", "debit_card"] = "credit_card"


class OrderIn(BaseModel):
    items: list[CartItem] = Field(min_length=1)
    customer: CustomerIn
    address: AddressIn
    shipping_service_id: int
    coupon: str | None = None
    payment: PaymentIn
