import pytest

from pagekit import page_count, paginate


@pytest.mark.parametrize(
    "total,per_page,expected",
    [(0, 10, 0), (1, 10, 1), (9, 10, 1), (10, 10, 1), (11, 10, 2), (30, 10, 3), (31, 10, 4), (7, 1, 7), (7, 3, 3)],
)
def test_page_count(total, per_page, expected):
    assert page_count(total, per_page) == expected


def test_paginate_empty():
    assert paginate([], 1, 10) == []


def test_paginate_exact_multiple_has_no_extra_page():
    items = list(range(20))
    assert paginate(items, 2, 10) == list(range(10, 20))
    assert paginate(items, 3, 10) == []


def test_paginate_single_item_pages():
    assert [paginate("abc", p, 1) for p in (1, 2, 3, 4)] == [["a"], ["b"], ["c"], []]
