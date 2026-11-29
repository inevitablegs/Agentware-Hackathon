import pytest

from src.invoice import LineItem, apply_discount, subtotal, total

ITEMS = [LineItem("coffee", 3.50, 2), LineItem("bagel", 2.25)]


def test_subtotal():
    assert subtotal(ITEMS) == pytest.approx(9.25)


def test_subtotal_empty():
    assert subtotal([]) == 0


def test_discount():
    assert apply_discount(100, 15) == pytest.approx(85)


def test_discount_out_of_range():
    with pytest.raises(ValueError):
        apply_discount(100, 120)


def test_total_without_discount():
    assert total(ITEMS, tax_rate=0.08) == 9.99


def test_total_with_tax_and_discount():
    assert total(ITEMS, tax_rate=0.08, discount_percent=10) == 8.99
