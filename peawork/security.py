from __future__ import annotations

import base64
import hashlib
import json
import hmac
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request

from .config import get_settings

# Argon2id is the default in argon2-cffi. Parameters target ~50-100 ms on a
# modern server and are stored inside each hash, allowing rehash-on-login.
_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16)

MIN_PASSWORD_LENGTH = 12


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def password_needs_rehash(stored_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


def password_problems(password: str) -> list[str]:
    problems: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(f"must be at least {MIN_PASSWORD_LENGTH} characters")
    if not any(c.islower() for c in password):
        problems.append("must contain a lowercase letter")
    if not any(c.isupper() for c in password):
        problems.append("must contain an uppercase letter")
    if not any(c.isdigit() for c in password):
        problems.append("must contain a digit")
    return problems


def generate_password(length: int = 24) -> str:
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$%^&*-_"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if not password_problems(value):
            return value


def new_token() -> str:
    """Opaque bearer/session token. Only the hash is persisted."""
    return secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def constant_time_equals(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return hmac.compare_digest(left, right)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; normalise to aware UTC for comparisons."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def client_ip(request: Request) -> str | None:
    settings = get_settings()
    if settings.behind_proxy:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
        real_ip = request.headers.get("x-real-ip")
        if real_ip:
            return real_ip.strip()[:64]
    return request.client.host[:64] if request.client else None


# ---------------------------------------------------------------------------
# TOTP (Time-based One-Time Password) per RFC 6238
# ---------------------------------------------------------------------------

def _base32_decode(secret: str) -> bytes:
    """Decode a base32-encoded secret key."""
    return base64.b32decode(secret.upper())


def compute_totp_at(secret: str, step: int, digits: int = 6) -> str:
    """Compute a TOTP for an explicit RFC 6238 time step."""
    secret_bytes = _base32_decode(secret)
    counter = int(step).to_bytes(8, byteorder="big")
    digest = hmac.new(secret_bytes, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0xF
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** digits)).zfill(digits)


def compute_totp(secret: str, interval: int = 30, digits: int = 6) -> str:
    """Compute a TOTP value per RFC 6238 for the current time step."""
    return compute_totp_at(secret, int(time.time()) // interval, digits)


def compute_hotp(secret: str, counter: int, digits: int = 6) -> str:
    """Compute an HOTP value per RFC 4226 (counter-based OTP).

    Args:
        secret: Base32-encoded secret key
        counter: The counter value (incremented each use)
        digits: Number of digits in the OTP (default 6)

    Returns:
        A string of <digits> numeric characters.
    """
    secret_bytes = _base32_decode(secret)
    counter_bytes = counter.to_bytes(8, byteorder="big")
    hmac_sha1 = hmac.new(secret_bytes, counter_bytes, hashlib.sha1).digest()
    offset = hmac_sha1[-1] & 0xF
    code = hmac_sha1[offset:offset + 4]
    code_int = struct.unpack(">I", code)[0]
    code_int = code_int & 0x7FFFFFFF
    code_int = code_int % (10 ** digits)
    return str(code_int).zfill(digits)


def generate_backup_codes(count: int = 8, digits: int = 8) -> list[str]:
    """Generate a list of one-time backup codes for account recovery.

    Args:
        count: Number of backup codes to generate (default 8)
        digits: Number of digits per code (default 8)

    Returns:
        A list of random digit strings.
    """
    codes = []
    alphabet = "0123456789"
    for _ in range(count):
        code = "".join(secrets.choice(alphabet) for _ in range(digits))
        codes.append(code)
    return codes


# ---------------------------------------------------------------------------
# MFA Enforcement
# ---------------------------------------------------------------------------

MFA_EXEMPT_ROLES = frozenset({"admin", "super_admin", "hr"})


def mfa_enrolled(user) -> bool:
    return bool(getattr(user, "mfa_enabled", False) and getattr(user, "mfa_secret", None))


def mfa_enrollment_required(user, org=None) -> bool:
    """True when the organisation mandates MFA and the user has not enrolled."""
    from .features import feature_enabled

    if str(getattr(user, "role", "")).lower() in MFA_EXEMPT_ROLES:
        return False
    return feature_enabled("mfa_required", org) and not mfa_enrolled(user)


def enforce_mfa(user, org=None) -> bool:
    """True when this user's next login must complete an MFA challenge."""
    if mfa_enrolled(user):
        return True
    return mfa_enrollment_required(user, org)


def verify_mfa_token(user, token: str, *, window: int = 1) -> bool:
    """Verify a 6-digit TOTP, accepting one adjacent time step of clock drift.

    Only a stored secret is required here: the enrollment flow must be able to
    verify the first code before ``mfa_enabled`` is switched on.  Login routes
    separately require :func:`mfa_enrolled` before accepting a challenge.
    """
    if not getattr(user, "mfa_secret", None):
        return False
    token = str(token or "").strip()
    if not token.isdigit():
        return False
    step = int(time.time()) // 30
    for offset in range(-window, window + 1):
        if hmac.compare_digest(compute_totp_at(user.mfa_secret, step + offset), token):
            return True
    return False


def verify_mfa_backup_code(user, code: str) -> bool:
    """Consume a one-time backup code using constant-time comparison."""
    stored = getattr(user, "mfa_backup_codes", None)
    if not stored:
        return False
    try:
        codes = json.loads(stored)
    except (TypeError, ValueError):
        return False
    if not isinstance(codes, list):
        return False
    candidate = str(code or "").strip()
    for index, expected in enumerate(codes):
        if hmac.compare_digest(str(expected), candidate):
            codes.pop(index)
            user.mfa_backup_codes = json.dumps(codes)
            return True
    return False


def generate_mfa_backup_code(user, used: bool = True) -> str | None:
    """Generate or rotate a single backup code for the user.

    Args:
        user: The User object
        used: If True, mark the used code as consumed (remove from list).
              If False, just return a new code without modifying the list.

    Returns:
        A backup code string, or None if no codes available.
    """
    import json

    codes = []
    if user.mfa_backup_codes:
        codes = json.loads(user.mfa_backup_codes)

    if not codes:
        return None

    if used:
        # Consume and return the first code.
        code = codes.pop(0)
        user.mfa_backup_codes = json.dumps(codes)
        return code

    # Add a new code at the beginning without consuming an existing one.
    new_code = generate_backup_codes(count=1, digits=6)[0]
    codes.insert(0, new_code)
    user.mfa_backup_codes = json.dumps(codes)
    return new_code


# ---------------------------------------------------------------------------
# Exported symbols
# ---------------------------------------------------------------------------

__all__ = [
    "hash_password",
    "verify_password",
    "password_needs_rehash",
    "password_problems",
    "generate_password",
    "new_token",
    "hash_token",
    "constant_time_equals",
    "client_ip",
    "compute_totp",
    "compute_totp_at",
    "compute_hotp",
    "generate_backup_codes",
    "mfa_enrolled",
    "mfa_enrollment_required",
    "enforce_mfa",
    "verify_mfa_token",
    "verify_mfa_backup_code",
    "generate_mfa_backup_code",
]
