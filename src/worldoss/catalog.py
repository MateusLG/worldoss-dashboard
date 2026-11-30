from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

Fit = Literal["M", "F"]
FIT_LABEL: dict[str, str] = {"M": "Masculino", "F": "Feminino"}
SIZES: dict[str, tuple[str, ...]] = {
    "M": ("PP", "P", "M", "G", "GG", "XG", "XG2", "XG3"),
    "F": ("PP", "P", "M", "G", "GG"),
}
MAX_QTY_PER_ITEM = 10
MAX_PIECES_PER_ORDER = 20

# Peça dobrada; o Melhor Envio agrupa as peças na embalagem.
PIECE_WIDTH_CM = 30
PIECE_LENGTH_CM = 25
PIECE_HEIGHT_CM = 3
PIECE_WEIGHT_KG = 0.25


@dataclass(frozen=True)
class Product:
    slug: str
    name: str
    collection: str
    batch: str
    price: Decimal
    sizes: dict[str, tuple[str, ...]]


PRODUCTS: dict[str, Product] = {
    p.slug: p
    for p in (
        Product(
            slug="jesus-saves-bro",
            name="Rash Guard Jesus Saves Bro",
            collection="Jesus Saves Bro",
            batch="Lote 01",
            price=Decimal("150.00"),
            sizes=SIZES,
        ),
        Product(
            slug="depois-da-queda",
            name="Rash Guard Depois da Queda",
            collection="Depois da Queda",
            batch="Lote 01",
            price=Decimal("150.00"),
            sizes=SIZES,
        ),
    )
}


class CartItem(BaseModel):
    product: str
    fit: Fit
    size: str
    qty: int


def validate_item(item: CartItem) -> Product:
    product = PRODUCTS.get(item.product)
    if product is None:
        raise ValueError("Produto inexistente.")
    if item.size not in product.sizes.get(item.fit, ()):
        raise ValueError(f"Tamanho {item.size} não existe na modelagem {FIT_LABEL[item.fit]}.")
    if not 1 <= item.qty <= MAX_QTY_PER_ITEM:
        raise ValueError(f"Quantidade por tamanho deve ficar entre 1 e {MAX_QTY_PER_ITEM}.")
    return product


def total_pieces(items: list[CartItem]) -> int:
    for item in items:
        validate_item(item)
    total = sum(item.qty for item in items)
    if total == 0:
        raise ValueError("O carrinho está vazio.")
    if total > MAX_PIECES_PER_ORDER:
        raise ValueError(
            f"Máximo de {MAX_PIECES_PER_ORDER} peças por pedido. "
            "Para pedidos de equipe, fale com a gente no WhatsApp."
        )
    return total


def items_subtotal(items: list[CartItem]) -> Decimal:
    return sum((PRODUCTS[i.product].price * i.qty for i in items), Decimal("0"))
