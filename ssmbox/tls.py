"""TLS posture: refuse to communicate with AWS over an unverified connection.

An unverified HTTPS request is treated as a hard failure rather than a warning.
"""

from __future__ import annotations

import ssl
import warnings


def truststore_is_injected() -> bool:
    """True when something has replaced ``ssl.SSLContext`` with truststore."""
    return "truststore" in type(ssl.create_default_context()).__module__


def extract_truststore() -> bool:
    """Restore stock ``ssl`` when an explicit custom CA bundle is configured."""
    if not truststore_is_injected():
        return False
    try:
        try:
            from pip._vendor import truststore as _truststore
        except ImportError:
            import truststore as _truststore  # type: ignore[no-redef]

        _truststore.extract_from_ssl()
        return True
    except Exception:
        return False


def fail_closed_on_unverified_requests() -> None:
    """Promote urllib3's InsecureRequestWarning to an exception."""
    try:
        from urllib3.exceptions import InsecureRequestWarning
    except ImportError:
        return
    warnings.simplefilter("error", InsecureRequestWarning)
