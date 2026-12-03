"""Helpers to pick a cover image for a catalog item."""

from urllib.parse import unquote, urlparse

_TAG_PRIORITY = {"detail": 0, "thumb": 1, "search": 2}


def gme_key(value: str) -> str:
    """Normalise a .gme URL or file name to a comparable lookup key."""
    path = urlparse(value).path
    name = unquote(path.rsplit("/", 1)[-1])
    return name.casefold()


def _image_rank(image: dict) -> tuple[int, int]:
    tags = image.get("tags") or []
    tag_rank = min((_TAG_PRIORITY[t] for t in tags if t in _TAG_PRIORITY), default=3)
    try:
        dimension = int(image.get("dimension") or 0)
    except (TypeError, ValueError):
        dimension = 0
    return tag_rank, -dimension


def select_image_url(item: dict) -> str | None:
    """Return the best cover URL for a catalog item, if any."""
    images = [image for image in item.get("images") or [] if image.get("url")]
    if images:
        best = min(images, key=_image_rank)
        return str(best["url"])
    img = item.get("img")
    return str(img) if img else None
