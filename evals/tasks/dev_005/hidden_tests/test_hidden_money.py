from decimal import Decimal

import pytest

from invoicer import Invoice, LineItem, tax_for


def test_tax_is_exact_decimal():
    result = tax_for(Decimal("0.10"))
    assert isinstance(result, Decimal)
    assert result == Decimal("0.02")


def test_reduced_rate_exact():
    assert tax_for(Decimal("19.99"), "reduced") == Decimal("0.9995")


def test_half_up_rounding_on_invoice():
    # 0.9995 + 0.0005 tax pieces -> exact 1.0000; float math would drift.
    inv = Invoice([LineItem("a", Decimal("19.99"), category="reduced"), LineItem("b", Decimal("0.01"), category="reduced")])
    assert inv.tax == Decimal("1.00")
    assert inv.total == Decimal("21.00")


def test_rounding_boundary():
    inv = Invoice([LineItem("x", Decimal("0.025"), category="standard")])  # tax 0.005 -> 0.01 half-up
    assert inv.tax == Decimal("0.01")


def test_unknown_category():
    with pytest.raises(ValueError):
        tax_for(Decimal("1"), "luxury")
