"""
Create or update «التاني بخصم 15%»: two jars of the same product and size,
the second 15% off. Data, not a migration — run it once per environment:

    python manage.py setup_second_jar_promotion            # the default list
    python manage.py setup_second_jar_promotion --dry-run  # say what it would do
    python manage.py setup_second_jar_promotion --slugs a,b,c
    python manage.py setup_second_jar_promotion --deactivate

Idempotent: found by its key, so a second run updates the same row. Saudi
sidr, royal honey and anything filed under `offers` are refused even if
listed. Stackable, so the dashboard's free-shipping promotion still applies
next to it; not combinable with coupons, so a WELCOME or reorder code
replaces it.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.promotions.models import Promotion, PromotionType

KEY = "second-jar-15"
NAME = "التاني بخصم 15%"
DESCRIPTION = "خد برطمانين من نفس النوع والحجم، والتاني بخصم 15%"
DEFAULT_SLUGS = [
    "asl-nwara-albrsym",      # عسل نوارة البرسيم
    "asl-almwalh",            # عسل الموالح
    "black-seed-honey",       # عسل حبة البركة
    "anise-honey",            # عسل الينسون
    "honey-with-nuts",        # عسل الطاقة بالمكسرات
    "shma-asl-tbyay",         # شمع عسل طبيعي
    "egyptian-sidr-honey",    # عسل سدر مصري
    "palestinian-makhtoum",   # المختوم الفلسطيني
]
EXCLUDED_SLUGS = {"saudi-sidr-honey", "royal-honey", "royal-jelly"}
OFFERS_SLUG = "offers"


def _in_offers(product) -> bool:
    category = product.category
    while category is not None:
        if category.slug == OFFERS_SLUG:
            return True
        category = category.parent
    return False


class Command(BaseCommand):
    help = "Create/update the «التاني بخصم 15%» second-jar promotion (key second-jar-15)."

    def add_arguments(self, parser):
        parser.add_argument("--slugs", default="", help="Comma-separated product slugs (default: the built-in list)")
        parser.add_argument("--dry-run", action="store_true", help="Print what would change and roll back")
        parser.add_argument("--deactivate", action="store_true", help="Switch the promotion off and stop")

    def handle(self, *args, **options):
        from apps.catalog.models import Product

        if options["deactivate"]:
            updated = Promotion.objects.filter(key=KEY).update(is_active=False)
            self.stdout.write(f"{KEY}: {'deactivated' if updated else 'not found, nothing to do'}")
            return

        slugs = [s.strip() for s in (options["slugs"] or "").split(",") if s.strip()] or DEFAULT_SLUGS
        products, skipped = [], []
        for slug in slugs:
            product = Product.objects.select_related("category__parent").filter(slug=slug).first()
            if product is None:
                skipped.append((slug, "not found"))
            elif slug in EXCLUDED_SLUGS or slug.startswith("royal"):
                skipped.append((slug, "excluded (Saudi sidr / royal)"))
            elif _in_offers(product):
                skipped.append((slug, "excluded (offers category)"))
            else:
                products.append(product)
        if not products:
            raise CommandError("No product left to scope the promotion to — nothing changed.")

        with transaction.atomic():
            promotion, created = Promotion.objects.update_or_create(
                key=KEY,
                defaults={
                    "name": NAME,
                    "description": DESCRIPTION,
                    "promotion_type": PromotionType.BUY_X_GET_Y,
                    "buy_quantity": 1,
                    "get_quantity": 1,
                    "get_discount_percent": 15,
                    "per_variant": True,
                    "combinable_with_coupons": False,
                    "stackable": True,
                    "is_active": True,
                    "start_date": None,
                    "end_date": None,
                },
            )
            promotion.products.set(products)
            promotion.categories.clear()
            promotion.brands.clear()

            self.stdout.write(f"{'Created' if created else 'Updated'} promotion #{promotion.pk} «{NAME}» (key {KEY})")
            self.stdout.write("  buy 1 get 1 at 15% off, per variant, stackable, not with coupons, active")
            for product in products:
                self.stdout.write(f"  + {product.slug} (#{product.pk})")
            for slug, reason in skipped:
                self.stdout.write(self.style.WARNING(f"  - {slug}: {reason}"))
            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING("Dry run: rolled back, nothing saved."))
