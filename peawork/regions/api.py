"""REST surface for region packs (``/api/v2/regions``)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from ..db import get_db
from ..deps import csrf_guard, require_user
from ..domain import Role
from ..models import Organization
from ..services.bootstrap import get_organization
from .apply import apply_region_pack
from .models import RegionPack
from .service import (
    annual_leave_days,
    generate_public_holidays,
    get_region,
    list_regions,
    payroll_components,
    region_summary,
)

router = APIRouter(
    prefix="/api/v2/regions", tags=["regions"], dependencies=[Depends(csrf_guard)]
)


def _pack_or_404(code: str) -> RegionPack:
    pack = get_region(code)
    if pack is None:
        raise HTTPException(status_code=404, detail=f"Unknown region: {code}")
    return pack


def _gross(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise HTTPException(status_code=400, detail="gross must be a decimal amount") from exc
    if amount < 0:
        raise HTTPException(status_code=400, detail="gross cannot be negative")
    return amount


@router.get("")
def regions_catalog(
    year: int | None = Query(default=None, ge=1900, le=2200),
    user=Depends(require_user()),
):
    return {
        "count": len(list_regions()),
        "regions": [region_summary(pack, year=year) for pack in list_regions()],
    }


@router.get("/{code}")
def region_detail(
    code: str,
    year: int | None = Query(default=None, ge=1900, le=2200),
    user=Depends(require_user()),
):
    return region_summary(_pack_or_404(code), year=year)


@router.get("/{code}/holidays")
def region_holidays(
    code: str,
    year: int | None = Query(default=None, ge=1900, le=2200),
    user=Depends(require_user()),
):
    return {
        "code": code.upper(),
        "year": year,
        "holidays": generate_public_holidays(_pack_or_404(code), year),
    }


@router.get("/{code}/leave")
def region_leave(
    code: str,
    years_of_service: float = Query(default=0, ge=0, le=60),
    user=Depends(require_user()),
):
    pack = _pack_or_404(code)
    return {
        "code": pack.code,
        "country": pack.name,
        "years_of_service": years_of_service,
        "annual_days": annual_leave_days(pack, years_of_service=years_of_service),
        "rule": pack.leave.as_dict(),
    }


@router.get("/{code}/payroll")
def region_payroll(
    code: str,
    gross: str = Query(default="5000"),
    periods_per_year: int | None = Query(default=None, ge=1, le=366),
    user=Depends(require_user()),
):
    pack = _pack_or_404(code)
    try:
        result = payroll_components(
            pack, _gross(gross), periods_per_year=periods_per_year
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"code": pack.code, "currency": pack.currency, "components": result.as_dict()}


@router.post("/{code}/apply")
def apply_pack(
    code: str,
    request: Request,
    payload: dict = Body(default_factory=dict),
    db=Depends(get_db),
    user=Depends(require_user(Role.ADMIN)),
):
    """Seed the current organisation's leave types and holidays from a pack."""
    org_context = getattr(request.state, "org", None)
    org = db.get(Organization, org_context.id) if org_context else get_organization(db)
    if org is None:
        raise HTTPException(status_code=404, detail="No organisation is configured")
    try:
        year = int(payload["year"]) if payload.get("year") is not None else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="year must be an integer") from exc
    try:
        return apply_region_pack(
            db,
            org,
            code,
            year=year,
            update_org=bool(payload.get("update_org", False)),
            actor=user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
