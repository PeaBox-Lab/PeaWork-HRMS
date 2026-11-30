"""SSO (OIDC) and SCIM 2.0 provisioning support.

Disabled by default.  When ``PEAWORK_SSO_ENABLED`` is set the OIDC routes in
``peawork.sso_routes`` are mounted; SCIM provisioning additionally requires
``PEAWORK_SCIM_ENABLED`` and a bearer token (``PEAWORK_SCIM_BEARER_TOKEN``).

Security notes:
* SCIM filters are parsed into SQLAlchemy expressions using an allow-list of
  real columns.  Values are always bound parameters, never string-concatenated.
* The OIDC flow uses the provider's authorization code + userinfo endpoint over
  TLS.  It does not silently trust client-supplied identity claims.
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import Boolean, ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from .config import get_settings
from .domain import Role
from .models import Organization, User
from .security import hash_password, new_token, utcnow
from .services.bootstrap import get_organization

SCIM_USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
SCIM_LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"

# SCIM attribute -> real SQLAlchemy column (never a raw column name string).
SCIM_COLUMNS: dict[str, Any] = {
    "id": User.id,
    "externalid": User.sso_provider_subject,
    "username": User.email,
    "emails": User.email,
    "active": User.active,
    "name.formatted": User.full_name,
    "name.familyname": User.full_name,
    "name.givenname": User.full_name,
    "displayname": User.full_name,
}


def _display_name_from_claims(claims: Mapping[str, Any]) -> str:
    """Extract a full name from common OIDC / SAML claim names."""
    for key in ("name", "full_name", "display_name"):
        if claims.get(key):
            return str(claims[key])
    first = claims.get("given_name") or ""
    last = claims.get("family_name") or ""
    if first and last:
        return f"{first} {last}".strip()
    if first or last:
        return str(first or last)
    return str(claims.get("preferred_username") or claims.get("email") or "Unknown User")


def _email_from_claims(claims: Mapping[str, Any]) -> str:
    email = claims.get("email")
    if email:
        return str(email).strip().lower()
    for item in claims.get("emails") or []:
        if isinstance(item, str) and item.strip():
            return item.strip().lower()
        if isinstance(item, Mapping) and item.get("value"):
            return str(item["value"]).strip().lower()
    preferred = claims.get("preferred_username")
    if preferred and "@" in str(preferred):
        return str(preferred).strip().lower()
    return ""


def scim_filter_to_expression(filter_str: str | None) -> ColumnElement[bool] | None:
    """Convert a small, safe subset of SCIM filters to a bound SQL expression.

    Supported forms: ``attr eq "value"``, ``attr ne "value"`` and ``attr pr``.
    Unsupported filters return ``None`` (they are ignored rather than passed to
    the database as SQL text).
    """
    if not filter_str or not isinstance(filter_str, str):
        return None
    text = filter_str.strip()
    for operator in (" eq ", " ne ", " pr", " EQ ", " NE ", " PR"):
        if operator not in text:
            continue
        attr, _, raw = text.partition(operator)
        column = SCIM_COLUMNS.get(attr.strip().lower())
        if column is None:
            return None
        op = operator.strip().lower()
        if op == "pr":
            return column.is_not(None)
        value = raw.strip().strip('"').strip("'").strip()
        if not value:
            return None
        if column is User.active:
            value = value.lower()
            if value not in {"true", "false"}:
                return None
            expression: ColumnElement[bool] = column.is_(value == "true")
        elif column is User.id:
            expression = column == value
        elif isinstance(column.type, Boolean):
            expression = column.is_(value.lower() == "true")
        else:
            expression = column.ilike(f"%{value}%") if op == "ne" else column.ilike(value)
        return ~expression if op == "ne" else expression
    return None


# Backwards-compatible helper retained for callers that expect a parser name.
def scim_attribute_filter_to_sql(filter_str: str, attr_map: dict[str, str] | None = None) -> str:
    """Validate a filter; returns only a canonical marker, never executable SQL."""
    expression = scim_filter_to_expression(filter_str)
    return "safe" if expression is not None else ""


def _scim_user_resource(user: User) -> dict[str, Any]:
    name = {
        "formatted": user.full_name,
        "familyName": user.full_name.split()[-1] if user.full_name else "",
        "givenName": user.full_name.split()[0] if user.full_name else "",
    }
    resource: dict[str, Any] = {
        "schemas": [SCIM_USER_SCHEMA],
        "id": str(user.id),
        "externalId": user.sso_provider_subject or str(user.id),
        "userName": user.email,
        "name": name,
        "displayName": user.full_name,
        "emails": [{"value": user.email, "type": "work", "primary": True}],
        "active": bool(user.active),
        "meta": {
            "resourceType": "User",
            "created": user.created_at.isoformat() if user.created_at else "",
            "lastModified": user.updated_at.isoformat() if user.updated_at else "",
        },
    }
    if user.sso_picture:
        resource["photos"] = [{"value": user.sso_picture}]
    return resource


def scim_list_users(
    db: Session,
    *,
    filter: str | None = None,
    start_index: int = 1,
    count: int = 10,
    sort_by: str | None = None,
    org_id: Any = None,
) -> dict[str, Any]:
    """SCIM ``GET /Users`` response with parameterised filtering."""
    start_index = max(1, int(start_index or 1))
    count = min(100, max(1, int(count or 10)))
    stmt = select(User)
    count_stmt = select(func.count(User.id))
    if org_id is not None:
        stmt = stmt.where(User.org_id == org_id)
        count_stmt = count_stmt.where(User.org_id == org_id)
    expression = scim_filter_to_expression(filter)
    if expression is not None:
        stmt = stmt.where(expression)
        count_stmt = count_stmt.where(expression)
    sort_column = {
        "username": User.email,
        "emails": User.email,
        "active": User.active,
        "name.formatted": User.full_name,
    }.get((sort_by or "").lower(), func.coalesce(User.updated_at, User.created_at))
    stmt = stmt.order_by(sort_column.asc()).offset((start_index - 1) * count).limit(count)
    total = int(db.scalar(count_stmt) or 0)
    resources = [_scim_user_resource(user) for user in db.scalars(stmt).all()]
    return {
        "schemas": [SCIM_LIST_SCHEMA],
        "totalResults": total,
        "startIndex": start_index,
        "itemsPerPage": len(resources),
        "Resources": resources,
    }


def scim_get_user(db: Session, user_id: str, *, org_id: Any = None) -> dict[str, Any] | None:
    user = db.get(User, user_id)
    if user is None or (org_id is not None and user.org_id != org_id):
        return None
    return _scim_user_resource(user)


def _primary_email(emails: Any) -> str:
    for item in emails or []:
        if isinstance(item, str) and "@" in item:
            return item.strip().lower()
        if isinstance(item, Mapping) and item.get("value"):
            return str(item["value"]).strip().lower()
    return ""


def scim_create_user(
    db: Session,
    *,
    user_name: str,
    emails: list[Any] | None = None,
    given_name: str | None = None,
    family_name: str | None = None,
    password: str | None = None,
    org: Organization | None = None,
) -> dict[str, Any]:
    """Create or update a user from a SCIM ``POST /Users`` payload."""
    email = _primary_email(emails) or str(user_name or "").strip().lower()
    if not email or "@" not in email:
        raise ValueError("A valid userName or primary email is required")
    org = org or get_organization(db)
    if org is None:
        raise ValueError("No organisation is configured")
    user = db.scalar(
        select(User).where(User.email == email, User.org_id == org.id)
    )
    full_name = " ".join(part for part in (given_name, family_name) if part).strip() or email.split("@")[0]
    if user is None:
        user = User(
            org_id=org.id,
            email=email,
            full_name=full_name,
            password_hash=hash_password(password or new_token()),
            must_change_password=bool(password),
            role=Role.EMPLOYEE,
            is_sso_user=True,
            sso_provider="scim",
            sso_provider_subject=str(user_name or email),
            active=True,
        )
        db.add(user)
    else:
        user.full_name = full_name
        if not user.is_sso_user:
            user.is_sso_user = True
            user.sso_provider = "scim"
            user.sso_provider_subject = str(user_name or email)
    user.updated_at = utcnow()
    db.flush()
    return _scim_user_resource(user)


def _name_value(value: Any) -> str:
    if isinstance(value, Mapping):
        for key in ("formatted", "givenName", "familyName"):
            if value.get(key):
                return str(value[key])
    return str(value or "")


def scim_update_user(
    db: Session,
    *,
    user_id: str,
    operations: list[dict[str, Any]],
    org_id: Any = None,
) -> dict[str, Any] | None:
    """Apply SCIM PATCH operations using the standard ``op`` key."""
    user = db.get(User, user_id)
    if user is None or (org_id is not None and user.org_id != org_id):
        return None
    for operation in operations or []:
        if not isinstance(operation, Mapping):
            continue
        op = str(operation.get("op") or operation.get("operation") or "").lower()
        path = str(operation.get("path") or "").lower()
        value = operation.get("value")
        if op == "replace" and path in {"active", "active eq true"}:
            user.active = bool(value)
        elif op == "replace" and path in {"emails", "username", "userName".lower()}:
            email = _primary_email([value]) if path == "emails" else str(value or "").strip().lower()
            if email and "@" in email:
                user.email = email
        elif op == "replace" and path in {"name", "displayname", "name.formatted"}:
            name = _name_value(value)
            if name:
                user.full_name = name[:160]
        elif op == "add" and path == "emails" and not user.email:
            user.email = _primary_email([value])
        elif op == "remove" and path == "active":
            user.active = False
    user.updated_at = utcnow()
    db.flush()
    return _scim_user_resource(user)


def scim_delete_user(db: Session, user_id: str, *, org_id: Any = None) -> dict[str, Any] | None:
    """Soft-delete a SCIM user by marking the account inactive."""
    user = db.get(User, user_id)
    if user is None or (org_id is not None and user.org_id != org_id):
        return None
    user.active = False
    user.updated_at = utcnow()
    db.flush()
    return _scim_user_resource(user)


def scim_provision_user(db: Session, *, operation: str, user_data: dict[str, Any]) -> dict[str, Any] | None:
    op = (operation or "").lower()
    payload = user_data or {}
    if op == "query":
        return scim_list_users(db, filter=payload.get("filter"))
    if op == "create":
        name = payload.get("name") or {}
        return scim_create_user(
            db,
            user_name=payload.get("userName", ""),
            emails=payload.get("emails", []),
            given_name=name.get("givenName") if isinstance(name, Mapping) else None,
            family_name=name.get("familyName") if isinstance(name, Mapping) else None,
        )
    if op == "patch":
        return scim_update_user(
            db, user_id=payload.get("id", ""), operations=payload.get("Operations", [])
        )
    if op == "delete":
        return scim_delete_user(db, payload.get("id", ""))
    if op == "get":
        return scim_get_user(db, payload.get("id", ""))
    return None


# ---------------------------------------------------------------------------
# OIDC helpers
# ---------------------------------------------------------------------------

def sso_login_url(state: str) -> str:
    """Build the provider authorization URL with a CSRF state value."""
    settings = get_settings()
    if not settings.sso_authorization_endpoint or not settings.sso_client_id:
        raise ValueError("OIDC authorization endpoint and client ID are required")
    redirect = settings.sso_redirect_url or f"{settings.base_url}/sso/callback"
    params = {
        "response_type": "code",
        "client_id": settings.sso_client_id,
        "redirect_uri": redirect,
        "scope": settings.sso_scope,
        "state": state,
    }
    separator = "&" if "?" in settings.sso_authorization_endpoint else "?"
    return settings.sso_authorization_endpoint + separator + urllib.parse.urlencode(params)


def sso_logout_url() -> str | None:
    settings = get_settings()
    if not settings.sso_enabled or not settings.sso_provider:
        return None
    base = settings.base_url.rstrip("/")
    return f"{base}/sso/logout"


def exchange_code_for_claims(code: str) -> dict[str, Any]:
    """Exchange an authorization code and fetch trusted userinfo claims."""
    settings = get_settings()
    if not settings.sso_token_endpoint or not settings.sso_userinfo_endpoint:
        raise ValueError("OIDC token and userinfo endpoints are required")
    redirect = settings.sso_redirect_url or f"{settings.base_url}/sso/callback"
    with httpx.Client(timeout=10) as client:
        token_response = client.post(
            settings.sso_token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect,
                "client_id": settings.sso_client_id or "",
                "client_secret": settings.sso_client_secret or "",
            },
            headers={"Accept": "application/json"},
        )
        token_response.raise_for_status()
        access_token = token_response.json().get("access_token")
        if not access_token:
            raise ValueError("OIDC token endpoint returned no access token")
        info = client.get(
            settings.sso_userinfo_endpoint,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        info.raise_for_status()
        claims = info.json()
    if not isinstance(claims, Mapping):
        raise ValueError("OIDC userinfo response is invalid")
    return dict(claims)


def sso_upsert_user(
    db: Session,
    claims: Mapping[str, Any],
    *,
    org: Organization | None = None,
) -> User | None:
    """Find or create a local user from trusted IdP userinfo claims."""
    email = _email_from_claims(claims)
    if not email or "@" not in email:
        return None
    org = org or get_organization(db)
    if org is None:
        return None
    subject = str(claims.get("sub") or email)
    user = db.scalar(select(User).where(User.email == email, User.org_id == org.id))
    if user is None:
        user = User(
            org_id=org.id,
            email=email,
            full_name=_display_name_from_claims(claims)[:160],
            password_hash=hash_password(new_token()),
            role=Role.EMPLOYEE,
            active=True,
            is_sso_user=True,
            sso_provider=settings_provider(),
            sso_provider_subject=subject,
            sso_picture=str(claims.get("picture"))[:500] if claims.get("picture") else None,
        )
        db.add(user)
    else:
        user.is_sso_user = True
        user.sso_provider = settings_provider()
        user.sso_provider_subject = subject
        if claims.get("picture"):
            user.sso_picture = str(claims["picture"])[:500]
        user.full_name = _display_name_from_claims(claims)[:160]
        user.updated_at = utcnow()
    user.last_login_at = datetime.now(timezone.utc)
    db.flush()
    return user


def settings_provider() -> str:
    return get_settings().sso_provider or "oidc"


__all__ = [
    "SCIM_USER_SCHEMA",
    "SCIM_LIST_SCHEMA",
    "_display_name_from_claims",
    "scim_filter_to_expression",
    "scim_attribute_filter_to_sql",
    "scim_list_users",
    "scim_get_user",
    "scim_create_user",
    "scim_update_user",
    "scim_delete_user",
    "scim_provision_user",
    "sso_login_url",
    "sso_logout_url",
    "exchange_code_for_claims",
    "sso_upsert_user",
]
