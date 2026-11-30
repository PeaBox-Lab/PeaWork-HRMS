from __future__ import annotations

from fastapi import Response

from .config import Settings


def set_auth_cookies(
    response: Response, settings: Settings, *, session_token: str, csrf_token: str
) -> None:
    max_age = settings.session_ttl_hours * 3600
    response.set_cookie(
        settings.session_cookie_name,
        session_token,
        max_age=max_age,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
        domain=settings.cookie_domain,
    )
    response.set_cookie(
        settings.csrf_cookie_name,
        csrf_token,
        max_age=max_age,
        httponly=False,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
        domain=settings.cookie_domain,
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        settings.session_cookie_name, path="/", domain=settings.cookie_domain
    )
    response.delete_cookie(
        settings.csrf_cookie_name, path="/", domain=settings.cookie_domain
    )
    clear_mfa_cookie(response, settings)


MFA_COOKIE_NAME = "pw_mfa_pending"


def set_mfa_cookie(response: Response, settings: Settings, *, token: str) -> None:
    response.set_cookie(
        MFA_COOKIE_NAME,
        token,
        max_age=settings.mfa_challenge_minutes * 60,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/mfa",
        domain=settings.cookie_domain,
    )


def clear_mfa_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(MFA_COOKIE_NAME, path="/mfa", domain=settings.cookie_domain)
