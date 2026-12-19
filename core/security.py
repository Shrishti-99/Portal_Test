"""Input validation so the agent can only be pointed at approved portal hosts."""

import os
from typing import List
from urllib.parse import urlparse

DEFAULT_ALLOWED_SUFFIXES = ("mazdaeur.com",)


def allowed_suffixes() -> List[str]:
    extra = [s.strip().lower().lstrip(".") for s in os.environ.get("PORTAL_ALLOWED_HOSTS", "").split(",") if s.strip()]
    return list(DEFAULT_ALLOWED_SUFFIXES) + extra


def validate_portal_url(url: str, label: str = "Portal URL") -> str:
    """Returns the cleaned URL or raises ValueError. Only https URLs on approved host suffixes are accepted."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https":
        raise ValueError(f"{label} must use https://")
    if parsed.username or parsed.password:
        raise ValueError(f"{label} must not embed credentials")
    host = (parsed.hostname or "").lower()
    if not any(host == s or host.endswith("." + s) for s in allowed_suffixes()):
        raise ValueError(
            f"{label} host '{host}' is not approved. Allowed: {', '.join(allowed_suffixes())} "
            "(extend with the PORTAL_ALLOWED_HOSTS environment variable)."
        )
    return parsed.geturl()
