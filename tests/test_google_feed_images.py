"""Only clean product photos go to Google (apps.catalog.feeds._clean_photos)."""
from types import SimpleNamespace

from apps.catalog.feeds import _images_for


def _image(name, alt="", primary=False, variant_id=None, order=0, pk=0):
    return SimpleNamespace(
        image=SimpleNamespace(name=f"products/1/images/{name}"), alt_text=alt,
        is_primary=primary, variant_id=variant_id, sort_order=order, pk=pk,
    )


def _names(images, variant_id=1):
    product = SimpleNamespace(images=SimpleNamespace(all=lambda: images))
    return [i.image.name.rsplit("/", 1)[-1] for i in _images_for(product, SimpleNamespace(id=variant_id))]


def test_an_offer_design_gives_way_to_the_products_clean_photos():
    images = [
        _image("offer-makhtoum-kilo-710.jpg", "عرض كيلو المختوم", primary=True),
        _image("makhtoum-kilo-photo.jpg", order=1),
        _image("makhtoum-kilo-top.jpg", order=2),
    ]
    assert _names(images) == ["makhtoum-kilo-photo.jpg", "makhtoum-kilo-top.jpg"]


def test_a_product_with_only_an_offer_design_keeps_it():
    assert _names([_image("offer-trial-399-v3.jpg", primary=True)]) == ["offer-trial-399-v3.jpg"]


def test_text_cards_stay_out_of_the_extra_photos():
    images = [
        _image("citrus-main-v2.jpg", "عسل الموالح 1 كيلو", primary=True),
        _image("citrus-side-v2.jpg", "عسل الموالح: المكونات والمميزات وطرق الاستخدام", order=1),
        _image("citrus-spoon.jpg", "", order=2),
    ]
    assert _names(images) == ["citrus-main-v2.jpg", "citrus-spoon.jpg"]


def test_a_sizes_own_photo_still_leads_and_a_photo_without_alt_text_is_fine():
    images = [_image("shared.jpg", None, primary=True), _image("kilo.jpg", None, variant_id=1, order=5)]
    assert _names(images) == ["kilo.jpg", "shared.jpg"]
