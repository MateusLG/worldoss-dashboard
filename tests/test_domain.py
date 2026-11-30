from decimal import Decimal

import pytest

from worldoss.catalog import CartItem, total_pieces, validate_item
from worldoss.cpf import is_valid_cpf, normalize_cpf
from worldoss.money import money


def test_valid_cpf() -> None:
    assert is_valid_cpf("123.456.789-09") is True
    assert is_valid_cpf("12345678909") is True


def test_invalid_cpf() -> None:
    assert is_valid_cpf("111.111.111-11") is False
    assert is_valid_cpf("123.456.789-00") is False
    assert is_valid_cpf("123") is False


def test_normalize_cpf() -> None:
    assert normalize_cpf("123.456.789-09") == "12345678909"


def test_money_rounds_half_up() -> None:
    assert money("10.005") == Decimal("10.01")
    assert money(150) == Decimal("150.00")


def test_validate_item_accepts_known_size() -> None:
    validate_item(CartItem(product="jesus-saves-bro", fit="M", size="XG3", qty=1))
    validate_item(CartItem(product="jesus-saves-bro", fit="F", size="GG", qty=10))


def test_validate_item_rejects_size_not_in_fit() -> None:
    with pytest.raises(ValueError):
        validate_item(CartItem(product="jesus-saves-bro", fit="F", size="XG", qty=1))


def test_validate_item_rejects_qty_out_of_range() -> None:
    with pytest.raises(ValueError):
        validate_item(CartItem(product="jesus-saves-bro", fit="M", size="M", qty=0))
    with pytest.raises(ValueError):
        validate_item(CartItem(product="jesus-saves-bro", fit="M", size="M", qty=11))


def test_total_pieces_limit() -> None:
    items = [
        CartItem(product="jesus-saves-bro", fit="M", size="M", qty=10),
        CartItem(product="jesus-saves-bro", fit="M", size="G", qty=10),
    ]
    assert total_pieces(items) == 20
    with pytest.raises(ValueError):
        total_pieces([*items, CartItem(product="jesus-saves-bro", fit="F", size="P", qty=1)])


def test_validate_item_rejects_unknown_product() -> None:
    with pytest.raises(ValueError, match="Produto inexistente"):
        validate_item(CartItem(product="nao-existe", fit="M", size="M", qty=1))


def test_total_pieces_counts_across_products() -> None:
    items = [
        CartItem(product="jesus-saves-bro", fit="M", size="M", qty=10),
        CartItem(product="depois-da-queda", fit="F", size="P", qty=10),
    ]
    assert total_pieces(items) == 20
    with pytest.raises(ValueError, match="Máximo"):
        total_pieces([*items, CartItem(product="depois-da-queda", fit="M", size="G", qty=1)])
