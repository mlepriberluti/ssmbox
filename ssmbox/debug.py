"""Redacted AWS HTTP debug logging for ssmbox.

When ``--debug`` is active, every AWS SDK request/response is printed to stderr
with sensitive headers (``Authorization``, ``X-Amz-Security-Token``, etc.)
replaced by ``[REDACTED]``.
"""

from __future__ import annotations

import re
import sys
from typing import Any, TextIO

SENSITIVE_HEADERS = frozenset({
    "authorization",
    "x-amz-security-token",
    "cookie",
    "set-cookie",
    "proxy-authorization",
})

_HEADER_LINE_RE = re.compile(
    r"(?im)^(\s*(?:authorization|x-amz-security-token|cookie|set-cookie|proxy-authorization)\s*:\s*).+$"
)

_DEBUG_ENABLED = False
_DEBUG_STREAM: TextIO | None = None


def enable_debug(enabled: bool = True, stream: TextIO | None = None) -> None:
    """Toggle global redacted AWS debug logging."""
    global _DEBUG_ENABLED, _DEBUG_STREAM
    _DEBUG_ENABLED = bool(enabled)
    _DEBUG_STREAM = stream


def is_debug_enabled() -> bool:
    return _DEBUG_ENABLED


def redact_headers(headers: dict[Any, Any] | None) -> dict[str, str]:
    """Return a copy of ``headers`` with sensitive values replaced by ``[REDACTED]``."""
    redacted: dict[str, str] = {}
    for raw_k, raw_v in (headers or {}).items():
        key = raw_k.decode("utf-8", errors="replace") if isinstance(raw_k, bytes) else str(raw_k)
        if key.lower() in SENSITIVE_HEADERS:
            redacted[key] = "[REDACTED]"
        else:
            val = raw_v.decode("utf-8", errors="replace") if isinstance(raw_v, bytes) else str(raw_v)
            redacted[key] = val
    return redacted


def redact_text(text: str) -> str:
    """Redact sensitive header lines inside arbitrary log text."""
    if not text:
        return text
    return _HEADER_LINE_RE.sub(r"\1[REDACTED]", text)


def attach_debug_hooks(session: Any, stream: TextIO | None = None, force: bool = False) -> Any:
    """Attach botocore request/response hooks to ``session`` when debug is enabled.

    Safe to call on mock/non-boto3 objects in unit tests (no-op if ``.events`` is absent).
    """
    if not force and not _DEBUG_ENABLED:
        return session
    events = getattr(session, "events", None)
    if events is None or not hasattr(events, "register"):
        return session
    if getattr(session, "_ssmbox_debug_attached", False):
        return session

    def _out() -> TextIO:
        return stream or _DEBUG_STREAM or sys.stderr

    def _on_before_send(request: Any, **_kwargs: Any) -> None:
        out = _out()
        try:
            print(f"[DEBUG AWS] --> {request.method} {request.url}", file=out)
            for k, v in sorted(redact_headers(request.headers).items()):
                print(f"[DEBUG AWS]     {k}: {v}", file=out)
        except Exception:
            pass
        return None

    def _on_after_call(http_response: Any = None, model: Any = None, **_kwargs: Any) -> None:
        out = _out()
        try:
            op = getattr(model, "name", "") if model is not None else ""
            status = getattr(http_response, "status_code", "?") if http_response is not None else "?"
            print(f"[DEBUG AWS] <-- {status} {op}".rstrip(), file=out)
        except Exception:
            pass

    events.register("before-send.*", _on_before_send)
    events.register("after-call.*", _on_after_call)
    try:
        session._ssmbox_debug_attached = True  # noqa: SLF001
    except Exception:
        pass
    return session
