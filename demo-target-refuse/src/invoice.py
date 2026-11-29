"""Invoice totals for a small shop."""
import math
from dataclasses import dataclass


@dataclass
class LineItem:
    name: str
    unit_price: float
    quantity: int = 1


def subtotal(items: list[LineItem]) -> float:
    """Sum of unit price times quantity for every line."""
    return math.fsum(item.unit_price * item.quantity for item in items)


def apply_discount(amount: float, percent: float) -> float:
    """Reduce an amount by a percentage between 0 and 100."""
    if not 0 <= percent <= 100:
        raise ValueError(f"discount must be between 0 and 100, got {percent}")
    return amount * (1 - percent / 100)


def total(items: list[LineItem], tax_rate: float, discount_percent: float = 0) -> float:
    """Subtotal, minus the discount, plus tax on the discounted amount, rounded to cents."""
    before_tax = apply_discount(subtotal(items), discount_percent)
    tax = before_tax * tax_rate
    return round(before_tax + tax, 2)
