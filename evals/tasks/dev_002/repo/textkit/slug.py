import re
import unicodedata

_NON_WORD = re.compile(r"[^a-z0-9]+")


def make_slug(text: str, sep: str = "-", max_length: int | None = None) -> str:
    """Lowercase ASCII slug: 'Héllo, World!' -> 'hello-world'."""
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = _NON_WORD.sub(sep, normalized.lower()).strip(sep)
    if max_length is not None and len(slug) > max_length:
        slug = slug[:max_length].rstrip(sep)
    return slug
