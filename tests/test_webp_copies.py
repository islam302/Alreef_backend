import io
import os

from django.core.management import call_command
from PIL import Image

from apps.core.webp import is_fresh, sibling_of, write_webp


def _png(path, size=(2400, 1600)):
    # Noise compresses badly as PNG, like a real photo does.
    Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3)).save(path, "PNG")
    return path


def test_writes_a_smaller_webp_sibling_capped_at_1200px(tmp_path):
    src = _png(tmp_path / "front.png")
    assert write_webp(src) is True
    webp = sibling_of(src)
    assert webp.name == "front.png.webp"
    with Image.open(webp) as im:
        assert im.format == "WEBP" and max(im.size) == 1200
    assert webp.stat().st_size < src.stat().st_size
    assert is_fresh(src)
    # Fresh: not rewritten.
    assert write_webp(src) is False


def test_skips_other_files_and_never_raises_on_a_broken_image(tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    assert write_webp(tmp_path / "notes.txt") is False
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    assert write_webp(broken) is False
    assert not sibling_of(broken).exists()


def test_a_replaced_original_gets_a_new_sibling(tmp_path):
    src = _png(tmp_path / "front.png", size=(600, 400))
    assert write_webp(src) is True
    made = src.stat().st_mtime
    os.utime(sibling_of(src), (made - 10, made - 10))  # the original changed after its copy
    assert not is_fresh(src)
    assert write_webp(src) is True
    assert is_fresh(src)


def test_command_covers_everything_under_media_root(tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    (tmp_path / "products" / "1").mkdir(parents=True)
    src = _png(tmp_path / "products" / "1" / "a.png", size=(800, 600))
    out = io.StringIO()
    call_command("make_webp", stdout=out)
    assert sibling_of(src).exists()
    assert "1 written" in out.getvalue()


def test_small_copies_for_srcset(tmp_path):
    src = _png(tmp_path / "front.png", size=(1600, 1600))
    assert write_webp(src) is True
    for width in (480, 800):
        copy = sibling_of(src, width)
        assert copy.name == f"front.png.{width}.webp"
        with Image.open(copy) as im:
            assert im.size == (width, width)
    assert sibling_of(src, 480).stat().st_size < sibling_of(src, 800).stat().st_size < sibling_of(src).stat().st_size
    assert write_webp(src) is False


def test_photos_that_already_have_the_full_copy_get_the_small_ones(tmp_path):
    src = _png(tmp_path / "front.png", size=(1600, 1600))
    write_webp(src)
    full = sibling_of(src).read_bytes()
    sibling_of(src, 480).unlink()
    assert write_webp(src) is True
    assert is_fresh(src, 480) and sibling_of(src).read_bytes() == full


def test_a_small_photo_gets_no_bigger_named_copy(tmp_path):
    src = _png(tmp_path / "small.png", size=(600, 600))
    write_webp(src)
    assert sibling_of(src, 480).exists() and not sibling_of(src, 800).exists()
    assert write_webp(src) is False


def test_a_replaced_photo_never_keeps_a_copy_of_the_old_one(tmp_path):
    src = _png(tmp_path / "front.png", size=(1600, 1600))
    write_webp(src)
    newer = src.stat().st_mtime + 60
    src.write_bytes(b"not an image")
    os.utime(src, (newer, newer))
    assert write_webp(src) is False
    assert not any(sibling_of(src, width).exists() for width in (None, 480, 800))
