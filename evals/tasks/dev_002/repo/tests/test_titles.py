from textkit import title_to_filename, truncate_title


def test_filename():
    assert title_to_filename("My First Post!") == "my-first-post.md"


def test_truncate_short_title_unchanged():
    assert truncate_title("Short") == "Short"


def test_truncate_long_title():
    out = truncate_title("word " * 30, limit=20)
    assert out.endswith("…") and len(out) <= 20
