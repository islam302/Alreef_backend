from .base import *  # noqa: F401,F403

DEBUG = False
SECRET_KEY = "test-secret-key"

# Read from the environment, like USER and PASSWORD below. These two were
# hardcoded to the host port that docker-compose.yml publishes for local work,
# which meant CI could never connect: a runner's Postgres service listens on
# 5432, and no environment variable could talk this module out of 5433.
# The defaults keep `pytest` working with no configuration on a developer's
# machine, which is what the hardcoding was for.
# NAME stays fixed: pytest-django derives the real test database by prefixing
# `test_`, and letting the environment change it would quietly rename the
# database developers already have locally. Only where to reach the server was
# ever the problem.
DATABASES["default"]["NAME"] = "test_alreef"  # noqa: F405
DATABASES["default"]["HOST"] = config("DB_HOST", default="localhost")  # noqa: F405
DATABASES["default"]["PORT"] = config("DB_PORT", default="5433")  # noqa: F405
DATABASES["default"]["USER"] = config("DB_USER", default="alreef")  # noqa: F405
DATABASES["default"]["PASSWORD"] = config("DB_PASSWORD", default="alreef")  # noqa: F405

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
SMS_PROVIDER = "console"  # noqa: F405
WHATSAPP_PROVIDER = "console"  # noqa: F405

CELERY_TASK_ALWAYS_EAGER = True  # noqa: F405
CELERY_TASK_EAGER_PROPAGATES = True  # noqa: F405

CACHES = {  # noqa: F405
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
}

MEDIA_ROOT = BASE_DIR / "test_media"  # noqa: F405

# The COD deposit is off unless a test asks for it (tests/test_cod_deposit.py).
# Most payment tests place a COD order through checkout and relabel its payment
# onto the gateway under test; with a deposit that order would have two.
PAYMENT_PROVIDERS = {  # noqa: F405
    **PAYMENT_PROVIDERS,  # noqa: F405
    "COD": {**PAYMENT_PROVIDERS["COD"], "DEPOSIT_AMOUNT": "0"},  # noqa: F405
}

# The subscription suite exercises the feature itself.
SUBSCRIPTIONS_ENABLED = True

# The tests price VAT at the Egyptian standard rate, whatever the shop's own
# setting is, so the tax maths stays covered.
from decimal import Decimal as _Decimal  # noqa: E402

EGYPT_VAT_RATE = _Decimal("0.14")
