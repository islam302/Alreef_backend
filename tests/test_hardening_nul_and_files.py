"""NUL bytes get a 400, not a 500; review images leave storage with their rows."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("url", ["/api/v1/search/?q=a%00b", "/api/v1/coupons/AB%00CD/"])
def test_nul_byte_is_a_clean_400(api_client, url):
    response = api_client.get(url)
    assert response.status_code == 400
    assert response.json()["success"] is False


def test_normal_search_still_works(api_client):
    assert api_client.get("/api/v1/search/?q=honey").status_code == 200


def _png():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "orange").save(buf, "PNG")
    return SimpleUploadedFile("Screenshot 2026-11-21 at 10.00.00.png", buf.getvalue(), content_type="image/png")


def test_chat_screenshot_gets_a_random_name_and_its_file_goes_with_it(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    from apps.reviews.models import ChatScreenshot

    shot = ChatScreenshot(image=_png())
    shot.save()
    name = shot.image.name
    assert "Screenshot" not in name and name.startswith("reviews/screenshots/") and name.endswith(".png")
    assert shot.image.storage.exists(name)
    shot.delete()
    assert not shot.image.storage.exists(name)
