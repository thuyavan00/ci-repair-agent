from decimal import Decimal

from invoicer import Invoice, LineItem


def test_single_item_totals():
    inv = Invoice([LineItem("widget", Decimal("10.00"), 2)])
    assert inv.net == Decimal("20.00")
    assert inv.tax == Decimal("4.00")
    assert inv.total == Decimal("24.00")


def test_mixed_categories():
    inv = Invoice()
    inv.add(LineItem("book", Decimal("12.50"), category="reduced"))
    inv.add(LineItem("pen", Decimal("1.99"), 3))
    inv.add(LineItem("bread", Decimal("2.00"), category="zero"))
    assert inv.net == Decimal("20.47")
    assert inv.tax == Decimal("1.82")
