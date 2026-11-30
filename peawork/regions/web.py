"""Server-rendered region-pack catalogue and country detail pages."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..deps import csrf_guard, require_user
from ..templating import render
from .service import (
    annual_leave_days,
    get_region,
    list_regions,
    payroll_components,
    region_summary,
)

router = APIRouter(dependencies=[Depends(csrf_guard)])


def _number(value: str | None, default: Decimal) -> Decimal:
    if not value:
        return default
    try:
        return Decimal(value)
    except InvalidOperation:
        return default


def _integer(value: str | None, default: int) -> int:
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


@router.get("/regions")
def regions_hub(request: Request, user=Depends(require_user())):
    return render(
        request,
        "regions/hub.html",
        regions=list_regions(),
        current_year=date.today().year,
    )


@router.get("/regions/{code}")
def region_detail(
    code: str,
    request: Request,
    gross: str = "",
    years: str = "",
    year: str = "",
    user=Depends(require_user()),
):
    pack = get_region(code)
    if pack is None:
        return render(
            request,
            "error.html",
            status_code=404,
            code=404,
            message=f"Unknown region: {code}",
        )
    selected_year = _integer(year, date.today().year)
    amount = _number(gross, Decimal("5000"))
    if amount < 0:
        amount = Decimal("0")
    tenure = Decimal(str(_number(years, Decimal("0"))))
    if tenure < 0:
        tenure = Decimal("0")
    try:
        components = payroll_components(pack, amount)
    except ValueError:
        components = payroll_components(pack, Decimal("0"))
    return render(
        request,
        "regions/detail.html",
        region=pack,
        detail=region_summary(pack, year=selected_year),
        gross=amount,
        years_of_service=tenure,
        annual_leave=annual_leave_days(pack, years_of_service=float(tenure)),
        components=components,
    )


@router.get("/regions/{code}/open")
def region_open(code: str, user=Depends(require_user())):
    """Small helper for links that only need to normalise the country code."""
    pack = get_region(code)
    if pack is None:
        return RedirectResponse("/regions", status_code=303)
    return RedirectResponse(f"/regions/{pack.code}", status_code=303)
