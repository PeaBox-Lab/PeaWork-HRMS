"""REST surface for organisation FX rates (``/api/v2/fx``)."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from ..db import get_db
from ..deps import csrf_guard, require_user
from ..domain import Role
from ..models import Organization
from ..services import fx as fx_service
from ..services.bootstrap import get_organization
from ..services.errors import ValidationError

router = APIRouter(
    prefix="/api/v2/fx", tags=["fx"], dependencies=[Depends(csrf_guard)]
)


def _org(db, request: Request) -> Organization:
    context = getattr(request.state, "org", None)
    org = db.get(Organization, context.id) if context else get_organization(db)
    if org is None:
        raise HTTPException(status_code=404, detail="No organisation is configured")
    return org


@router.get("/rates")
def list_fx_rates(
    request: Request,
    db=Depends(get_db),
    user=Depends(require_user()),
):
    org = _org(db, request)
    return [fx_service.rate_dict(rate) for rate in fx_service.list_rates(db, org.id)]


@router.post("/rates")
def set_fx_rate(
    request: Request,
    payload: dict = Body(...),
    db=Depends(get_db),
    user=Depends(require_user(Role.ADMIN)),
):
    """Create or update an effective-dated rate (admin only)."""
    org = _org(db, request)
    try:
        rate = fx_service.set_rate(
            db,
            org_id=org.id,
            actor=user,
            base_currency=payload.get("base_currency"),
            quote_currency=payload.get("quote_currency"),
            effective_date=payload.get("effective_date"),
            rate=payload.get("rate"),
            source=payload.get("source"),
            notes=payload.get("notes"),
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return fx_service.rate_dict(rate)


@router.get("/rate")
def resolve_fx_rate(
    request: Request,
    base: str = Query(...),
    quote: str = Query(...),
    on: str | None = Query(default=None),
    db=Depends(get_db),
    user=Depends(require_user()),
):
    """Resolve the effective rate, including inverse and cross paths."""
    org = _org(db, request)
    try:
        return fx_service.resolve_rate(db, org.id, base, quote, on).as_dict()
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/convert")
def convert_fx(
    request: Request,
    payload: dict = Body(...),
    db=Depends(get_db),
    user=Depends(require_user()),
):
    """Convert an amount using the organisation's effective FX rate."""
    org = _org(db, request)
    try:
        amount, quote = fx_service.convert(
            db,
            org.id,
            payload.get("amount"),
            payload.get("base_currency"),
            payload.get("quote_currency"),
            payload.get("on"),
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"amount": float(amount), "quote": quote.as_dict()}
