"""Short-lived, signed tokens for login challenges (SSO state, MFA pending)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from .config import get_settings


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign_payload(payload: dict[str, Any], *, ttl_seconds: int | None = None) -> str:
    """Return ``payload.signature``; payload carries an expiry when TTL is set."""
    body = dict(payload)
    body.setdefault("iat", int(time.time()))
    if ttl_seconds is not None:
        body["exp"] = int(time.time()) + int(ttl_seconds)
    raw = _encode(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(
        get_settings().secret_key.encode("utf-8"), raw.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{raw}.{signature}"


def read_payload(token: str | None, *, max_age_seconds: int | None = None) -> dict[str, Any] | None:
    """Verify and decode a signed token; return ``None`` if invalid or expired."""
    if not token or "." not in token:
        return None
    raw, signature = token.rsplit(".", 1)
    expected = hmac.new(
        get_settings().secret_key.encode("utf-8"), raw.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_decode(raw))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    expiry = payload.get("exp")
    if expiry is not None:
        if not isinstance(expiry, (int, float)) or time.time() > expiry:
            return None
    if max_age_seconds is not None:
        issued = payload.get("iat")
        if not isinstance(issued, (int, float)) or time.time() - issued > max_age_seconds:
            return None
    return payload


__all__ = ["sign_payload", "read_payload"]
