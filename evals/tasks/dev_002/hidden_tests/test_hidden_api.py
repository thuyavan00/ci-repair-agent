import textkit
from textkit.slug import make_slug


def test_public_api_exports():
    for name in ("slugify", "title_to_filename", "truncate_title"):
        assert hasattr(textkit, name), name
        assert name in textkit.__all__


def test_new_name_still_exists_and_matches():
    assert make_slug("A  B") == "a-b"
    assert textkit.slugify("A  B") == make_slug("A  B")


def test_max_length():
    assert textkit.slugify("one two three", max_length=7) == "one-two"
