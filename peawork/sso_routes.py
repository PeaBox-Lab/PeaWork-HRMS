"""OIDC login and SCIM 2.0 provisioning routes.

Both are opt-in: OIDC requires ``PEAWORK_SSO_ENABLED``; SCIM additionally
requires ``PEAWORK_SCIM_ENABLED`` and a bearer token.  The routes are mounted
from ``main.py`` only when the corresponding flags are on.
"""

from __future__ import annotations

import hmac
import secrets
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from .challenges import read_payload, sign_payload
from .config import get_settings
from .cookies import clear_auth_cookies, set_auth_cookies, set_mfa_cookie
from .db import get_db
from .security import enforce_mfa, hash_token, mfa_enrolled, new_csrf_token
from .services.auth import create_session
from .sso import (
    SCIM_LIST_SCHEMA,
    SCIM_USER_SCHEMA,
    exchange_code_for_claims,
    scim_create_user,
    scim_delete_user,
    scim_get_user,
    scim_list_users,
    scim_update_user,
    sso_login_url,
    sso_upsert_user,
)

scim_router = APIRouter(prefix="/scim/v2", tags=["scim"])
sso_router = APIRouter(prefix="/sso", tags=["sso"])

STATE_COOKIE = "pw_sso_state"


def _scim_org(request: Request):
    """Return the organisation resolved by request middleware, if any."""
    return getattr(request.state, "org", None)


def _scim_guard(request: Request) -> None:
    settings = get_settings()
    if not settings.sso_enabled or not settings.scim_enabled or not settings.scim_bearer_token:
        raise HTTPException(status_code=404, detail="SCIM provisioning is not enabled")
    supplied = request.headers.get("authorization", "")
    if not supplied.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="SCIM bearer token required")
    token = supplied[7:].strip()
    if not hmac.compare_digest(hash_token(token), hash_token(settings.scim_bearer_token)):
        raise HTTPException(status_code=401, detail="Invalid SCIM bearer token")


@scim_router.get("/Users", dependencies=[Depends(_scim_guard)])
def scim_users_list(
    request: Request,
    filter: str | None = None,
    startIndex: int = 1,
    count: int = 10,
    sortBy: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    org = _scim_org(request)
    return scim_list_users(
        db,
        filter=filter,
        start_index=startIndex,
        count=count,
        sort_by=sortBy,
        org_id=org.id if org else None,
    )


@scim_router.post("/Users", dependencies=[Depends(_scim_guard)], status_code=201)
def scim_users_create(
    request: Request, payload: dict[str, Any], db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        name = payload.get("name") or {}
        return scim_create_user(
            db,
            user_name=payload.get("userName", ""),
            emails=payload.get("emails", []),
            given_name=name.get("givenName") if isinstance(name, dict) else None,
            family_name=name.get("familyName") if isinstance(name, dict) else None,
            password=payload.get("password"),
            org=_scim_org(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@scim_router.get("/Users/{user_id}", dependencies=[Depends(_scim_guard)])
def scim_users_get(
    request: Request, user_id: UUID, db: Session = Depends(get_db)
) -> dict[str, Any]:
    org = _scim_org(request)
    resource = scim_get_user(db, str(user_id), org_id=org.id if org else None)
    if resource is None:
        raise HTTPException(status_code=404, detail="User not found")
    return resource


@scim_router.patch("/Users/{user_id}", dependencies=[Depends(_scim_guard)])
def scim_users_patch(
    request: Request,
    user_id: UUID,
    payload: dict[str, Any],
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    org = _scim_org(request)
    resource = scim_update_user(
        db,
        user_id=str(user_id),
        operations=payload.get("Operations", []),
        org_id=org.id if org else None,
    )
    if resource is None:
        raise HTTPException(status_code=404, detail="User not found")
    return resource


@scim_router.delete("/Users/{user_id}", dependencies=[Depends(_scim_guard)], status_code=204)
def scim_users_delete(
    request: Request, user_id: UUID, db: Session = Depends(get_db)
) -> Response:
    org = _scim_org(request)
    if scim_delete_user(db, str(user_id), org_id=org.id if org else None) is None:
        raise HTTPException(status_code=404, detail="User not found")
    return Response(status_code=204)


@sso_router.get("/login")
def sso_login() -> Response:
    settings = get_settings()
    if not settings.sso_enabled:
        raise HTTPException(status_code=404, detail="SSO is not enabled")
    state = secrets.token_urlsafe(24)
    response = RedirectResponse(sso_login_url(state), status_code=303)
    response.set_cookie(
        STATE_COOKIE,
        sign_payload({"state": state}, ttl_seconds=600),
        max_age=600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/sso",
    )
    return response


@sso_router.get("/callback")
def sso_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> Response:
    settings = get_settings()
    if error or not code:
        return RedirectResponse("/login?error=SSO+authorization+failed", status_code=303)
    saved = read_payload(request.cookies.get(STATE_COOKIE))
    if not saved or not state or not hmac.compare_digest(str(saved.get("state")), state):
        return RedirectResponse("/login?error=SSO+state+mismatch", status_code=303)
    try:
        claims = exchange_code_for_claims(code)
        user = sso_upsert_user(db, claims, org=_scim_org(request))
    except (ValueError, RuntimeError) as exc:
        return RedirectResponse(f"/login?error={exc}", status_code=303)
    if user is None or not user.active:
        return RedirectResponse("/login?error=SSO+account+not+found", status_code=303)
    if enforce_mfa(user, getattr(request.state, "org", None)):
        challenge = sign_payload(
            {"sub": str(user.id), "next": "/"},
            ttl_seconds=settings.mfa_challenge_minutes * 60,
        )
        target = "/mfa/challenge" if mfa_enrolled(user) else "/mfa/setup"
        response = RedirectResponse(target, status_code=303)
        clear_auth_cookies(response, settings)
        set_mfa_cookie(response, settings, token=challenge)
        return response
    raw_token, csrf_token, _ = create_session(
        db,
        user=user,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    db.commit()
    response = RedirectResponse("/", status_code=303)
    set_auth_cookies(response, settings, session_token=raw_token, csrf_token=csrf_token)
    response.delete_cookie(STATE_COOKIE, path="/sso")
    return response


@sso_router.get("/logout")
@sso_router.post("/logout")
def sso_logout() -> Response:
    settings = get_settings()
    response = RedirectResponse("/login?msg=Signed+out", status_code=303)
    clear_auth_cookies(response, settings)
    return response


__all__ = ["scim_router", "sso_router", "STATE_COOKIE"]
