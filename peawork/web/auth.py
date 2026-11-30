from __future__ import annotations

import base64
import json
import secrets
from datetime import date
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..challenges import read_payload, sign_payload
from ..config import get_settings
from ..cookies import (
    MFA_COOKIE_NAME,
    clear_auth_cookies,
    clear_mfa_cookie,
    set_auth_cookies,
    set_mfa_cookie,
)
from ..db import get_db
from ..deps import csrf_guard, request_ip, require_user
from ..domain import AuditAction
from ..models import Employee, User
from ..security import (
    enforce_mfa,
    generate_backup_codes,
    mfa_enrolled,
    password_problems,
    utcnow,
    verify_mfa_backup_code,
    verify_mfa_token,
    verify_password,
)
from ..services import audit
from ..services.auth import authenticate, change_password, create_session, revoke_session
from ..services.errors import ValidationError
from ..services.leave import balances_for
from ..templating import render
from .forms import text

router = APIRouter(dependencies=[Depends(csrf_guard)])


def safe_next(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


def _pending_mfa_user(request: Request, db: Session) -> tuple[User | None, str]:
    """Resolve the short-lived, signed MFA challenge cookie."""
    payload = read_payload(request.cookies.get(MFA_COOKIE_NAME))
    if not payload:
        return None, "/"
    try:
        user_id = UUID(str(payload.get("sub")))
    except (ValueError, TypeError):
        return None, "/"
    user = db.get(User, user_id)
    if user is None or not user.active:
        return None, "/"
    return user, safe_next(str(payload.get("next") or "/"))


def _new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _finish_login(
    request: Request, db: Session, user: User, destination: str
) -> RedirectResponse:
    settings = get_settings()
    raw_token, csrf_token, _ = create_session(
        db,
        user=user,
        ip=request_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    db.commit()
    response = RedirectResponse(destination, status_code=303)
    set_auth_cookies(response, settings, session_token=raw_token, csrf_token=csrf_token)
    clear_mfa_cookie(response, settings)
    return response


@router.get("/login")
def login_page(request: Request, next: str = ""):
    if getattr(request.state, "user", None):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", next=safe_next(next))


@router.post("/login")
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    ip = request_ip(request)
    existing = getattr(request.state, "session", None)
    if existing is not None:
        revoke_session(db, existing)

    user = authenticate(
        db, email=email, password=password, ip=ip, user_agent=request.headers.get("user-agent")
    )
    if user is None:
        return RedirectResponse("/login?error=Invalid+email+or+password", status_code=303)

    org = getattr(request.state, "org", None)
    if enforce_mfa(user, org):
        destination = safe_next(next)
        challenge = sign_payload(
            {"sub": str(user.id), "next": destination},
            ttl_seconds=settings.mfa_challenge_minutes * 60,
        )
        target = "/mfa/setup" if not mfa_enrolled(user) else "/mfa/challenge"
        response = RedirectResponse(target, status_code=303)
        clear_auth_cookies(response, settings)
        set_mfa_cookie(response, settings, token=challenge)
        return response

    raw_token, csrf_token, _ = create_session(
        db, user=user, ip=ip, user_agent=request.headers.get("user-agent")
    )
    # Commit now so the session is durable before the client follows the
    # redirect — the dependency-teardown commit happens after the response is
    # sent, which raced with the next request's middleware session lookup.
    db.commit()
    response = RedirectResponse(safe_next(next), status_code=303)
    set_auth_cookies(
        response, settings, session_token=raw_token, csrf_token=csrf_token
    )
    return response


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    session = getattr(request.state, "session", None)
    user = getattr(request.state, "user", None)
    if session is not None:
        revoke_session(db, session)
        if user is not None:
            audit.record(
                db,
                actor=user,
                action=AuditAction.LOGOUT,
                entity_type="auth",
                request=request,
            )
    response = RedirectResponse("/login?msg=Signed+out", status_code=303)
    clear_auth_cookies(response, settings)
    return response


@router.get("/mfa/challenge")
def mfa_challenge_page(request: Request, db: Session = Depends(get_db)):
    user, _ = _pending_mfa_user(request, db)
    if user is None or not mfa_enrolled(user):
        return RedirectResponse("/login?error=MFA+challenge+expired", status_code=303)
    return render(request, "mfa_challenge.html", mfa_user=user)


@router.post("/mfa/challenge")
def mfa_challenge_submit(
    request: Request,
    token: str = Form(""),
    backup_code: str = Form(""),
    db: Session = Depends(get_db),
):
    user, destination = _pending_mfa_user(request, db)
    if user is None or not mfa_enrolled(user):
        return RedirectResponse("/login?error=MFA+challenge+expired", status_code=303)
    valid = False
    if backup_code:
        valid = verify_mfa_backup_code(user, backup_code)
    elif token:
        valid = verify_mfa_token(user, token)
    if not valid:
        from ..services.auth import record_login_failure

        record_login_failure("invalid_mfa")
        audit.record(
            db,
            actor=user,
            action=AuditAction.LOGIN_FAILED,
            entity_type="auth",
            details={"reason": "invalid_mfa"},
            request=request,
        )
        return RedirectResponse("/mfa/challenge?error=Invalid+or+expired+code", status_code=303)
    audit.record(
        db,
        actor=user,
        action=AuditAction.LOGIN,
        entity_type="auth",
        details={"mfa": True},
        request=request,
    )
    return _finish_login(request, db, user, destination)


@router.get("/mfa/setup")
def mfa_setup_page(request: Request, db: Session = Depends(get_db)):
    user, _ = _pending_mfa_user(request, db)
    if user is None or mfa_enrolled(user):
        return RedirectResponse("/login?error=MFA+setup+not+available", status_code=303)
    secret = user.mfa_secret or _new_secret()
    if user.mfa_secret != secret:
        user.mfa_secret = secret
        db.flush()
    label = quote(f"{get_settings().app_name}:{user.email}")
    return render(
        request,
        "mfa_setup.html",
        mfa_user=user,
        mfa_secret=secret,
        otpauth_url=f"otpauth://totp/{label}?secret={secret}&issuer={quote(get_settings().app_name)}",
    )


@router.post("/mfa/setup")
def mfa_setup_start(request: Request, db: Session = Depends(get_db)):
    user, _ = _pending_mfa_user(request, db)
    if user is None or mfa_enrolled(user):
        return RedirectResponse("/login?error=MFA+setup+not+available", status_code=303)
    user.mfa_secret = _new_secret()
    codes = generate_backup_codes(count=8, digits=8)
    user.mfa_backup_codes = json.dumps(codes)
    db.flush()
    label = quote(f"{get_settings().app_name}:{user.email}")
    return render(
        request,
        "mfa_confirm.html",
        mfa_user=user,
        mfa_secret=user.mfa_secret,
        backup_codes=codes,
        otpauth_url=f"otpauth://totp/{label}?secret={user.mfa_secret}&issuer={quote(get_settings().app_name)}",
    )


@router.post("/mfa/confirm")
def mfa_setup_confirm(
    request: Request, token: str = Form(...), db: Session = Depends(get_db)
):
    user, destination = _pending_mfa_user(request, db)
    if user is None or not user.mfa_secret or not verify_mfa_token(user, token):
        return RedirectResponse("/mfa/setup?error=Invalid+verification+code", status_code=303)
    user.mfa_enabled = True
    user.updated_at = utcnow()
    audit.record(
        db, actor=user, action=AuditAction.UPDATE, entity_type="user",
        entity_id=user.id, details={"mfa_enabled": True}, request=request,
    )
    return _finish_login(request, db, user, destination)


@router.post("/mfa/disable")
def mfa_disable(
    request: Request,
    password: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user()),
):
    if not verify_password(password, user.password_hash):
        return RedirectResponse("/profile?error=Password+is+incorrect", status_code=303)
    user.mfa_enabled = False
    user.mfa_secret = None
    user.mfa_backup_codes = None
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="user",
        entity_id=user.id,
        details={"mfa_disabled": True},
        request=request,
    )
    return RedirectResponse("/profile?msg=MFA+disabled", status_code=303)


@router.get("/profile")
def profile(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user(allow_password_change=True)),
):
    employee = db.get(Employee, user.employee_id) if user.employee_id else None
    balances = (
        balances_for(db, org_id=user.org_id, employee_id=employee.id, year=date.today().year)
        if employee
        else []
    )
    return render(request, "profile.html", employee=employee, balances=balances)


@router.post("/profile")
def profile_update(
    request: Request,
    phone: str = Form(""),
    personal_email: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(allow_password_change=True)),
):
    if not user.employee_id:
        return RedirectResponse("/profile?error=Your+account+is+not+linked+to+an+employee", status_code=303)
    employee = db.get(Employee, user.employee_id)
    if employee is None or employee.org_id != user.org_id:
        return RedirectResponse("/profile?error=Employee+record+not+found", status_code=303)

    employee.phone = text(phone)
    employee.personal_email = text(personal_email)
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="employee",
        entity_id=employee.id,
        details={"changed": ["phone", "personal_email"], "self_service": True},
        request=request,
    )
    return RedirectResponse("/profile?msg=Profile+updated", status_code=303)


@router.post("/profile/password")
def password_change(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_user(allow_password_change=True)),
):
    if not verify_password(current_password, user.password_hash):
        return RedirectResponse("/profile?error=Current+password+is+incorrect", status_code=303)
    if new_password != confirm_password:
        return RedirectResponse("/profile?error=New+passwords+do+not+match", status_code=303)
    problems = password_problems(new_password)
    if problems:
        return RedirectResponse(
            "/profile?error=" + quote("; ".join(problems)), status_code=303
        )
    try:
        change_password(db, user, new_password)
    except ValidationError as exc:
        return RedirectResponse(f"/profile?error={exc.message}", status_code=303)
    audit.record(
        db,
        actor=user,
        action=AuditAction.UPDATE,
        entity_type="user",
        entity_id=user.id,
        details={"password_changed": True},
        request=request,
    )
    settings = get_settings()
    response = RedirectResponse("/login?msg=Password+changed.+Sign+in+again.", status_code=303)
    clear_auth_cookies(response, settings)
    return response


__all__ = ["router", "safe_next"]
