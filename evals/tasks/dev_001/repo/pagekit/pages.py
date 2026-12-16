"""Pagination helpers. Pages are 1-indexed."""

from typing import Sequence, TypeVar

T = TypeVar("T")


def page_count(total: int, per_page: int) -> int:
    """Number of pages needed to show `total` items, `per_page` at a time."""
    if per_page <= 0:
        raise ValueError("per_page must be positive")
    if total < 0:
        raise ValueError("total must be non-negative")
    return total // per_page


def paginate(items: Sequence[T], page: int, per_page: int) -> list[T]:
    """Items on `page`. Pages past the end are empty."""
    if page < 1:
        raise ValueError("page must be >= 1")
    if page > page_count(len(items), per_page):
        return []
    start = (page - 1) * per_page
    return list(items[start : start + per_page])


def page_window(page: int, total_pages: int, width: int = 5) -> list[int]:
    """Page numbers to show in a pager, centred on `page` where possible."""
    if total_pages <= 0:
        return []
    width = min(width, total_pages)
    first = max(1, min(page - width // 2, total_pages - width + 1))
    return list(range(first, first + width))
