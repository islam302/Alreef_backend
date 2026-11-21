"""
A per-recipient brake on the emails an anonymous request can make us send.

The IP throttles cap how fast one client can call an endpoint, but not how
many times one inbox is hit: from a handful of IPs, the password-reset form
could send thousands of emails a day to one person — a nuisance for them, and
a real risk to the shop's sending reputation (the same account delivers the
order emails). Here each (kind, address) pair gets at most one email per
`gap` and `per_day` a day. Callers answer exactly as if the email went out,
so the brake reveals nothing.
"""

import hashlib

from django.core.cache import cache


def may_email(address: str, kind: str, *, gap: int = 120, per_day: int = 5) -> bool:
    digest = hashlib.sha256((address or "").strip().lower().encode()).hexdigest()[:32]
    if not cache.add(f"mailguard:{kind}:{digest}:gap", 1, timeout=gap):
        return False
    day_key = f"mailguard:{kind}:{digest}:day"
    if cache.add(day_key, 1, timeout=86400):
        return True
    try:
        return cache.incr(day_key) <= per_day
    except ValueError:  # Expired between add and incr.
        cache.add(day_key, 1, timeout=86400)
        return True
