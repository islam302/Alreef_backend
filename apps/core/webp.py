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

Two smaller copies sit beside it, `front.png.480.webp` and `front.png.800.webp`,
for `/media/…/front.png?w=480` and `?w=800`: the storefront's srcset asks for
them (src/utils/photoSrcSet.js), so a card on a phone does not download the
1200 px copy. A missing one is answered with the full copy, then the original.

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
WIDTHS = (480, 800)
QUALITY = 80


def sibling_of(path: str | os.PathLike, width: int | None = None) -> Path:
    path = Path(path)
    return path.with_name(f"{path.name}.{width}.webp" if width else f"{path.name}.webp")


def is_fresh(path: str | os.PathLike, width: int | None = None) -> bool:
    """True when the sibling exists and is not older than the original."""
    path, webp = Path(path), sibling_of(path, width)
    try:
        return webp.stat().st_mtime >= path.stat().st_mtime
    except FileNotFoundError:
        return False


def write_webp(path: str | os.PathLike, *, force: bool = False) -> bool:
    """
    Write `path`'s WebP siblings. Returns True when at least one was written.

    Skipped when a sibling is already fresh, when a small one would be no
    smaller in pixels than the original, or when the file would not be smaller
    than the original (then the original is the better file to send). A sibling
    older than the original is removed when it cannot be rewritten, so nginx
    never picks a copy of the previous picture.
    """
    path = Path(path)
    if path.suffix.lower() not in SOURCE_SUFFIXES or not path.is_file():
        return False
    stale = [width for width in (None, *WIDTHS) if not is_fresh(path, width)]
    wanted = [None, *WIDTHS] if force else stale
    if not wanted:
        return False
    written = False
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            wanted = [width for width in wanted if not width or max(im.size) > width]
            if wanted:
                im = ImageOps.exif_transpose(im)
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
                for width in wanted:
                    written = _write_copy(im.copy(), path, sibling_of(path, width), width or MAX_EDGE) or written
    except Exception:  # noqa: BLE001 — a bad upload is served as it is, never breaks the save
        logger.warning("webp copies of %s not written", path, exc_info=True)
    for width in stale:
        if not is_fresh(path, width):
            sibling_of(path, width).unlink(missing_ok=True)
    return written


def _write_copy(im, path: Path, webp: Path, edge: int) -> bool:
    from PIL import Image

    tmp = webp.with_name(webp.name + ".tmp")
    try:
        im.thumbnail((edge, edge), Image.LANCZOS)
        im.save(tmp, "WEBP", quality=QUALITY, method=6)
        if tmp.stat().st_size >= path.stat().st_size:
            webp.unlink(missing_ok=True)
            return False
        os.replace(tmp, webp)
        return True
    finally:
        tmp.unlink(missing_ok=True)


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
