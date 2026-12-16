from .slug import make_slug


def truncate_title(title: str, limit: int = 60) -> str:
    title = " ".join(title.split())
    if len(title) <= limit:
        return title
    cut = title[: limit - 1].rsplit(" ", 1)[0]
    return cut + "…"


def title_to_filename(title: str, ext: str = "md") -> str:
    return f"{make_slug(title, max_length=80)}.{ext}"
