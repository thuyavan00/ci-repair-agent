import pytest

from pagekit import page_count, paginate, page_window


def test_page_count_exact():
    assert page_count(20, 10) == 2


def test_page_count_partial_last_page():
    assert page_count(25, 10) == 3


def test_paginate_middle_page():
    assert paginate(list(range(25)), 2, 10) == list(range(10, 20))


def test_paginate_last_partial_page():
    assert paginate(list(range(25)), 3, 10) == [20, 21, 22, 23, 24]


def test_paginate_rejects_page_zero():
    with pytest.raises(ValueError):
        paginate([1, 2, 3], 0, 2)


def test_page_count_rejects_bad_per_page():
    with pytest.raises(ValueError):
        page_count(10, 0)
