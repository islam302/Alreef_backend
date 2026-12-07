"""
WebP copies of uploaded images, served in their place to browsers that take them.

Product photos are uploaded as 1–2 MB PNGs straight from the camera or the
designer. Every image under MEDIA_ROOT gets a sibling `<name>.webp` (the
original name with `.webp` appended: `front.png` → `front.png.webp`), at most
MAX_EDGE pixels on its longer side. The edge nginx answers a request for
`/media/…/front.png` with the `.webp` sibling when the browser's Accept header
lists image/webp and the sibling exists, and with the original otherwise
(deploy/nginx/conf.d/default.conf). URLs, the API and the database are
unchanged, so nothing that links to an image has to know.

Siblings are written when an image is saved (on commit, see apps.core.apps)
and by `manage.py make_webp`, which the release runs to cover anything
uploaded before this existed or changed outside Django. Never raises: a photo
that cannot be converted is simply served as it is.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

SOURCE_SUFFIXES = {".png", ".jpg", ".jpeg"}
MAX_EDGE = 1200
QUALITY = 80


def sibling_of(path: str | os.PathLike) -> Path:
    path = Path(path)
    return path.with_name(path.name + ".webp")


def is_fresh(path: str | os.PathLike) -> bool:
    """True when the sibling exists and is not older than the original."""
    path, webp = Path(path), sibling_of(path)
    try:
        return webp.stat().st_mtime >= path.stat().st_mtime
    except FileNotFoundError:
        return False


def write_webp(path: str | os.PathLike, *, force: bool = False) -> bool:
    """
    Write `path`'s WebP sibling. Returns True when one was written.

    Skipped when the sibling is already fresh, or when it would not be
    smaller than the original (then the original is the better file to send,
    and a stale sibling is removed so nginx does not pick it).
    """
    path = Path(path)
    if path.suffix.lower() not in SOURCE_SUFFIXES or not path.is_file():
        return False
    if not force and is_fresh(path):
        return False
    webp = sibling_of(path)
    tmp = webp.with_name(webp.name + ".tmp")
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
            im.save(tmp, "WEBP", quality=QUALITY, method=6)
        if tmp.stat().st_size >= path.stat().st_size:
            tmp.unlink(missing_ok=True)
            webp.unlink(missing_ok=True)
            return False
        os.replace(tmp, webp)
        return True
    except Exception:  # noqa: BLE001 — a bad upload is served as it is, never breaks the save
        logger.warning("webp copy of %s not written", path, exc_info=True)
        tmp.unlink(missing_ok=True)
        return False


def write_for_instance(instance) -> None:
    """Siblings for every local image file field of a just-saved instance."""
    from django.db.models import ImageField

    for field in instance._meta.get_fields():
        if not isinstance(field, ImageField):
            continue
        file = getattr(instance, field.name, None)
        if not file:
            continue
        try:
            path = file.path  # local storage only; remote storages have none
        except (NotImplementedError, ValueError):
            continue
        write_webp(path)
