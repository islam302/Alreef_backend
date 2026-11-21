"""Every write a customer or a visitor can make carries its own rate limit,
on top of the generic per-IP / per-user one."""

from django.conf import settings
from django.urls import get_resolver

# Writes the generic 60/min (anon) or 300/min (user) rate is enough for:
# the address book, the wishlist, notification read marks and logout.
GENERIC_RATE_IS_ENOUGH = {
    "AddressViewSet", "WishlistAddView", "WishlistRemoveView", "NotificationMarkReadView",
    "NotificationPreferenceView", "LogoutView", "MeView",
}


def _walk(patterns, prefix=""):
    for p in patterns:
        if hasattr(p, "url_patterns"):
            yield from _walk(p.url_patterns, prefix + str(p.pattern))
        else:
            yield prefix + str(p.pattern), p.callback


def test_every_public_or_customer_write_has_a_scope():
    rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    missing = []
    for path, cb in _walk(get_resolver().url_patterns):
        if not path.startswith("api/v1/") or path.startswith("api/v1/admin"):
            continue
        cls = getattr(cb, "cls", None) or getattr(cb, "view_class", None)
        if cls is None or cls.__name__ in GENERIC_RATE_IS_ENOUGH:
            continue
        perms = {c.__name__ for c in getattr(cls, "permission_classes", [])}
        if perms & {"IsAdminUser", "IsStaff", "IsStaffUser", "IsAdmin"}:
            continue
        actions = getattr(cb, "actions", None) or {}
        methods = set(actions) if actions else {m for m in ("post", "put", "patch", "delete") if hasattr(cls, m)}
        if not methods & {"post", "put", "patch", "delete"}:
            continue
        scope = getattr(cls, "throttle_scope", None)
        if not scope or scope not in rates:
            missing.append(f"{path} ({cls.__name__})")
    assert not missing, "writes with no rate limit of their own:\n" + "\n".join(missing)
