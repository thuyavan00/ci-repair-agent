from decimal import Decimal

from .rates import load_rates

_RATES = load_rates()


def tax_for(amount: Decimal, category: str = "standard") -> Decimal:
    """Tax due on `amount` (not rounded)."""
    try:
        rate = _RATES[category]
    except KeyError:
        raise ValueError(f"unknown tax category {category!r}") from None
    return amount * rate
