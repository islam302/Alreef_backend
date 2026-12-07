"""
Write the WebP sibling of every PNG/JPEG under MEDIA_ROOT (see apps.core.webp).

    python manage.py make_webp            # missing or stale ones only
    python manage.py make_webp --force    # all of them again

Safe to run any time and as often as wanted; the release runs it.
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.core.webp import SOURCE_SUFFIXES, sibling_of, write_webp


class Command(BaseCommand):
    help = "Write WebP copies of uploaded images for nginx to serve to browsers that accept them."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Rewrite copies that are already up to date.")

    def handle(self, *args, force=False, **options):
        root = Path(settings.MEDIA_ROOT)
        if not root.is_dir():
            self.stdout.write(f"no media at {root}")
            return
        written = kept = 0
        before = after = 0
        for path in sorted(p for p in root.rglob("*") if p.suffix.lower() in SOURCE_SUFFIXES and p.is_file()):
            if write_webp(path, force=force):
                written += 1
            else:
                kept += 1
            webp = sibling_of(path)
            size = path.stat().st_size
            before += size
            after += webp.stat().st_size if webp.exists() else size
        self.stdout.write(
            f"webp: {written} written, {kept} unchanged; "
            f"{before / 1e6:.1f} MB of originals served as {after / 1e6:.1f} MB"
        )
