"""Tests for the top-10 economy region packs and their API/UI surfaces."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from peawork.db import session_scope
from peawork.models import Holiday, LeaveType, Organization
from peawork.regions import (
    REGION_CODES,
    annual_leave_days,
    generate_public_holidays,
    get_region,
    payroll_components,
)

from .helpers import api_headers, csrf, login_admin


EXPECTED_CODES = ("US", "CN", "DE", "JP", "GB", "IN", "FR", "RU", "IT", "BR")


def test_top_ten_economies_are_registered_in_gdp_order():
    assert REGION_CODES == EXPECTED_CODES
    ranks = [
        (get_region(code).gdp_rank_2026, get_region(code).currency)
        for code in REGION_CODES
    ]
    assert [rank for rank, _ in ranks] == list(range(1, 11))
    assert len({currency for _, currency in ranks}) >= 7


def test_payroll_components_are_progressive_and_balanced():
    us = get_region("US")
    result = payroll_components(us, "5000")
    assert result.currency == "USD"
    assert result.periods_per_year == 24
    assert result.annual_gross == Decimal("120000.00")
    assert result.income_tax == Decimal("901.96")
    assert result.employee_contributions == Decimal("382.50")
    assert result.employer_contributions == Decimal("382.50")
    assert result.net_pay == Decimal("3715.54")
    assert result.employer_cost == result.period_gross + result.employer_contributions

    higher = payroll_components(us, "15000")
    assert higher.income_tax > result.income_tax * 3

    try:
        payroll_components(us, "-10")
    except ValueError:
        pass
    else:
        raise AssertionError("negative gross must be rejected")


def test_leave_scales_with_tenure_and_holidays_are_deterministic():
    japan = get_region("JP")
    assert annual_leave_days(japan) == 10
    assert annual_leave_days(japan, years_of_service=10) == 20
    assert annual_leave_days(get_region("US")) == 0
    assert annual_leave_days(get_region("BR")) == 30

    germany = get_region("DE")
    holidays = generate_public_holidays(germany, 2026)
    by_name = {item["name"]: item["date"] for item in holidays}
    assert by_name["Good Friday"] == "2026-04-03"
    assert by_name["Easter Monday"] == "2026-04-06"
    assert by_name["German Unity Day"] == "2026-10-03"
    assert holidays == generate_public_holidays(germany, 2026)


def test_regions_api_catalog_detail_and_calculators(client):
    login_admin(client)
    catalog = client.get("/api/v2/regions")
    assert catalog.status_code == 200, catalog.text
    assert catalog.json()["count"] == 10
    assert [item["code"] for item in catalog.json()["regions"]] == list(EXPECTED_CODES)

    detail = client.get("/api/v2/regions/IN?year=2026")
    assert detail.status_code == 200
    body = detail.json()
    assert body["currency"] == "INR"
    assert body["annual_leave_at_25_years"] == 12
    assert any(item["name"] == "Republic Day" for item in body["generated_holidays"])

    holidays = client.get("/api/v2/regions/GB/holidays?year=2026")
    assert holidays.status_code == 200
    assert len(holidays.json()["holidays"]) >= 8

    leave = client.get("/api/v2/regions/JP/leave?years_of_service=10")
    assert leave.status_code == 200
    assert leave.json()["annual_days"] == 20

    payroll = client.get("/api/v2/regions/US/payroll?gross=5000")
    assert payroll.status_code == 200
    assert payroll.json()["components"]["net_pay"] == "3715.54"

    assert client.get("/api/v2/regions/ZZ").status_code == 404
    assert client.get("/api/v2/regions/US/payroll?gross=abc").status_code == 400


def test_regions_pages_render_and_estimator_accepts_query(client):
    login_admin(client)
    hub = client.get("/regions")
    assert hub.status_code == 200, hub.text[:500]
    assert "Top 10 economies" in hub.text
    assert "Region packs" in hub.text

    detail = client.get("/regions/JP?gross=400000&years=10&year=2026")
    assert detail.status_code == 200, detail.text[:500]
    assert "Japan defaults" in detail.text
    assert "400000" in detail.text
    assert "2026-01-01" in detail.text

    assert client.get("/regions/ZZ").status_code == 404
    redirect = client.get("/regions/jp/open")
    assert redirect.status_code == 303
    assert redirect.headers["location"] == "/regions/JP"


def test_region_packs_extend_country_metadata(client):
    from peawork.localization import get_country_profile

    for code, currency in (
        ("CN", "CNY"),
        ("JP", "JPY"),
        ("RU", "RUB"),
        ("BR", "BRL"),
    ):
        profile = get_country_profile(code)
        assert profile is not None
        assert profile.currency == currency
        assert profile.schemes

    login_admin(client)
    countries = client.get("/api/v1/metadata/countries", headers=api_headers(client))
    assert countries.status_code == 200
    codes = {item["code"] for item in countries.json()}
    assert set(EXPECTED_CODES) <= codes

    detail = client.get("/api/v1/metadata/countries/JP", headers=api_headers(client))
    assert detail.status_code == 200
    assert detail.json()["currency"] == "JPY"
    assert detail.json()["region_pack"]["gdp_rank_2026"] == 4


def test_apply_region_pack_seeds_leave_holidays_and_is_idempotent(client):
    with session_scope() as db:
        org = db.scalar(select(Organization).order_by(Organization.created_at).limit(1))
        from peawork.regions import apply_region_pack

        first = apply_region_pack(db, org, "JP", year=2026, update_org=True)
        assert first["code"] == "JP"
        assert first["leave_type_updated"] == 1
        assert first["holidays_created"] >= 10
        assert first["org_updated"] is True

        second = apply_region_pack(db, org, "JP", year=2026)
        assert second["holidays_created"] == 0
        assert second["holidays_skipped"] >= 10

        assert org.country_code == "JP"
        assert org.currency == "JPY"
        assert org.timezone == "Asia/Tokyo"
        leave = db.scalar(select(LeaveType).where(LeaveType.org_id == org.id, LeaveType.code == "EL"))
        assert leave.annual_entitlement == Decimal("10")
        holidays = db.scalars(select(Holiday).where(Holiday.org_id == org.id)).all()
        assert len(holidays) >= 10


def test_admin_settings_can_apply_a_region_pack(client):
    login_admin(client)
    response = client.post(
        "/admin/settings/region",
        data={
            "_csrf": csrf(client),
            "country_code": "DE",
            "year": "2026",
            "update_org": "on",
        },
    )
    assert response.status_code == 303, response.text[:500]
    assert "Germany" in response.headers["location"]

    settings = client.get("/admin/settings")
    assert settings.status_code == 200
    assert "Region pack" in settings.text
    assert "value=\"DE\" selected" in settings.text

    with session_scope() as db:
        org = db.scalar(select(Organization).order_by(Organization.created_at).limit(1))
        assert org.country_code == "DE"
        assert org.currency == "EUR"
        assert db.scalar(
            select(Holiday).where(Holiday.org_id == org.id, Holiday.name == "German Unity Day")
        ) is not None


def test_region_pack_api_apply(client):
    login_admin(client)
    applied = client.post(
        "/api/v2/regions/BR/apply",
        headers=api_headers(client),
        json={"year": 2026, "update_org": True},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["country"] == "Brazil"
    assert applied.json()["holidays_created"] >= 8

    with session_scope() as db:
        org = db.scalar(select(Organization).order_by(Organization.created_at).limit(1))
        assert org.country_code == "BR"
        assert org.currency == "BRL"

    assert client.post("/api/v2/regions/ZZ/apply", headers=api_headers(client), json={}).status_code == 404
