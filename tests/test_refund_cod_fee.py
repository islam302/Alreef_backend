"""The refund policy names the COD collection fee beside the deposit."""

import pytest

from apps.content.models import Page, PageSection
from apps.content.policy_pages import COD_FEE_REWRITE, DEPOSIT_SECTION, disclose_cod_fee

pytestmark = pytest.mark.django_db


def _deposit(body):
    page = Page.objects.filter(slug="refund-policy").first() or Page.objects.create(slug="refund-policy", title_ar="سياسة الاسترجاع")
    PageSection.objects.filter(page=page).delete()
    return PageSection.objects.create(page=page, kind="text", title=DEPOSIT_SECTION[0], body=body, sort_order=0)


def test_only_the_sentence_is_swapped():
    old, new = COD_FEE_REWRITE
    section = _deposit(DEPOSIT_SECTION[1].replace(new, old))
    assert disclose_cod_fee(Page, PageSection) == 1
    section.refresh_from_db()
    assert section.body == DEPOSIT_SECTION[1]
    assert disclose_cod_fee(Page, PageSection) == 0  # idempotent


def test_edited_section_is_left_alone():
    section = _deposit("نص كتبه الفريق بنفسه.")
    assert disclose_cod_fee(Page, PageSection) == 0
    section.refresh_from_db()
    assert section.body == "نص كتبه الفريق بنفسه."
