from invoicer import load_rates


def test_comments_and_blank_lines_ignored():
    rates = load_rates("# hi\n\nfood = 0.1  # cheap\n")
    assert list(rates) == ["food"]


def test_default_table_categories():
    assert set(load_rates()) == {"standard", "reduced", "zero"}
