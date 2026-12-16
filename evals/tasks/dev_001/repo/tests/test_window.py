from pagekit import page_window


def test_window_centred():
    assert page_window(5, 10) == [3, 4, 5, 6, 7]


def test_window_clamped_at_start():
    assert page_window(1, 10) == [1, 2, 3, 4, 5]


def test_window_clamped_at_end():
    assert page_window(10, 10) == [6, 7, 8, 9, 10]


def test_window_fewer_pages_than_width():
    assert page_window(2, 3) == [1, 2, 3]
