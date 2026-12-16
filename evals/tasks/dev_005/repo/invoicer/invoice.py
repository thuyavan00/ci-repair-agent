from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from .tax import tax_for

CENT = Decimal("0.01")


@dataclass(frozen=True)
class LineItem:
    description: str
    unit_price: Decimal
    quantity: int = 1
    category: str = "standard"

    @property
    def net(self) -> Decimal:
        return self.unit_price * self.quantity


@dataclass
class Invoice:
    items: list[LineItem] = field(default_factory=list)

    def add(self, item: LineItem) -> None:
        self.items.append(item)

    @property
    def net(self) -> Decimal:
        return sum((i.net for i in self.items), Decimal("0")).quantize(CENT, ROUND_HALF_UP)

    @property
    def tax(self) -> Decimal:
        total = sum((tax_for(i.net, i.category) for i in self.items), Decimal("0"))
        return total.quantize(CENT, ROUND_HALF_UP)

    @property
    def total(self) -> Decimal:
        return self.net + self.tax
