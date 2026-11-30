"""Organisation FX rates and multi-currency payroll tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import select

from peawork.db import session_scope
from peawork.domain import AuditAction, PayComponentType
from peawork.models import (
    AuditEvent,
    Employee,
    ExchangeRate,
    Organization,
    PayComponent,
    Payslip,
    User,
)
from peawork.services import fx as fx_service
from peawork.services import payroll as payroll_service
from peawork.services.errors import ValidationError

from .helpers import ADMIN_EMAIL, api_headers, login_admin, login_manager


def _context():
    with session_scope() as db:
        org = db.scalar(select(Organization).limit(1))
        admin = db.scalar(select(User).where(User.email == ADMIN_EMAIL))
        assert org is not None and admin is not None
        return org.id, admin


def test_rate_store_effective_dates_inverse_cross_and_validation(client):
    # The client fixture creates and bootstraps the shared test database.
    org_id, admin = _context()
    with session_scope() as db:
        fx_service.set_rate(
            db, org_id=org_id, actor=admin, base_currency="USD", quote_currency="EUR",
            effective_date="2026-01-01", rate="1.10", source="manual",
        )
        fx_service.set_rate(
            db, org_id=org_id, actor=admin, base_currency="usd", quote_currency="eur",
            effective_date="2026-06-01", rate="1.20", source="manual",
        )
        # Upsert on the same key updates rather than duplicating.
        fx_service.set_rate(
            db, org_id=org_id, actor=admin, base_currency="USD", quote_currency="EUR",
            effective_date="2026-01-01", rate="1.15", source="reviewed",
        )
        assert len(fx_service.list_rates(db, org_id)) == 2

        first = fx_service.resolve_rate(db, org_id, "USD", "EUR", "2026-03-01")
        assert first.rate == Decimal("1.15")
        assert first.effective_date == date(2026, 1, 1)
        assert first.path == ("USD", "EUR")

        later = fx_service.resolve_rate(db, org_id, "USD", "EUR", date(2026, 7, 1))
        assert later.rate == Decimal("1.20")

        inverse = fx_service.resolve_rate(db, org_id, "EUR", "USD", "2026-03-01")
        assert inverse.rate == pytest.approx(Decimal("1") / Decimal("1.15"))
        assert inverse.path == ("EUR", "USD")
        assert "inverse" in inverse.source

        identity = fx_service.resolve_rate(db, org_id, "EUR", "EUR", "2026-03-01")
        assert identity.rate == Decimal("1")
        assert identity.path == ("EUR",)

        amount, quote = fx_service.convert(db, org_id, "100.005", "EUR", "USD", "2026-03-01")
        assert amount == (Decimal("100.005") / Decimal("1.15")).quantize(Decimal("0.01"))
        assert quote.base == "EUR"

        # Cross rate through a pivot currency already in the table.
        fx_service.set_rate(
            db, org_id=org_id, actor=admin, base_currency="USD", quote_currency="GBP",
            effective_date="2026-01-01", rate="0.80",
        )
        fx_service.set_rate(
            db, org_id=org_id, actor=admin, base_currency="GBP", quote_currency="JPY",
            effective_date="2026-01-01", rate="150",
        )
        cross = fx_service.resolve_rate(db, org_id, "USD", "JPY", "2026-03-01")
        assert cross.rate == Decimal("120")
        assert cross.path == ("USD", "GBP", "JPY")

        with pytest.raises(ValidationError, match="must differ"):
            fx_service.set_rate(
                db, org_id=org_id, actor=admin, base_currency="USD", quote_currency="USD",
                effective_date="2026-01-01", rate="1",
            )
        with pytest.raises(ValidationError, match="positive"):
            fx_service.set_rate(
                db, org_id=org_id, actor=admin, base_currency="USD", quote_currency="CAD",
                effective_date="2026-01-01", rate="0",
            )
        with pytest.raises(ValidationError, match="ISO 4217"):
            fx_service.resolve_rate(db, org_id, "US", "EUR", "2026-03-01")
        with pytest.raises(ValidationError, match="No FX rate"):
            fx_service.resolve_rate(db, org_id, "USD", "CAD", "2026-03-01")

        audit = db.scalar(
            select(AuditEvent).where(
                AuditEvent.org_id == org_id,
                AuditEvent.entity_type == "exchange_rate",
                AuditEvent.action == AuditAction.UPDATE,
            )
        )
        assert audit is not None
        assert len(db.scalars(select(ExchangeRate).where(ExchangeRate.org_id == org_id)).all()) == 4


def test_fx_api_is_authenticated_and_admin_scoped(client, second_client):
    org_id, _ = _context()
    assert client.get("/api/v2/fx/rates").status_code in (401, 403)

    login_admin(client)
    headers = api_headers(client)
    created = client.post(
        "/api/v2/fx/rates",
        headers=headers,
        json={
            "base_currency": "EUR",
            "quote_currency": "USD",
            "effective_date": "2026-01-01",
            "rate": "1.10",
            "source": "manual",
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["rate"] == 1.1

    listed = client.get("/api/v2/fx/rates", headers=headers)
    assert listed.status_code == 200
    assert any(item["base_currency"] == "EUR" for item in listed.json())

    resolved = client.get(
        "/api/v2/fx/rate", headers=headers,
        params={"base": "USD", "quote": "EUR", "on": "2026-03-01"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["path"] == ["USD", "EUR"]

    converted = client.post(
        "/api/v2/fx/convert",
        headers=headers,
        json={"amount": "100", "base_currency": "EUR", "quote_currency": "USD", "on": "2026-03-01"},
    )
    assert converted.status_code == 200
    assert converted.json()["amount"] == 110.0

    bad = client.post(
        "/api/v2/fx/rates",
        headers=headers,
        json={"base_currency": "EUR", "quote_currency": "USD", "effective_date": "2026-01-01", "rate": "-1"},
    )
    assert bad.status_code == 400

    login_manager(second_client)
    denied = second_client.post(
        "/api/v2/fx/rates",
        headers=api_headers(second_client),
        json={"base_currency": "EUR", "quote_currency": "USD", "effective_date": "2026-01-01", "rate": "1.2"},
    )
    assert denied.status_code in (401, 403)
    assert org_id is not None


def _seed_euro_employee(org_id, admin) -> str:
    """Create one employee paid a known EUR amount with no statutory rules."""
    with session_scope() as db:
        component = PayComponent(
            org_id=org_id,
            name="FX Basic",
            code="FXBASIC",
            component_type=PayComponentType.EARNING,
            is_taxable=False,
            is_statutory=False,
            default_amount=Decimal("1000"),
            active=True,
        )
        db.add(component)
        db.flush()
        employee = Employee(
            org_id=org_id,
            employee_no="FX-EMP-1",
            first_name="Foreign",
            last_name="Payroll",
            country_code="US",
        )
        db.add(employee)
        db.flush()
        payroll_service.create_or_update_compensation(
            db,
            org_id=org_id,
            actor=admin,
            employee_id=employee.id,
            data={
                "base_salary": Decimal("1000"),
                "currency": "EUR",
                "payroll_frequency": "monthly",
                "tax_regime": "us_federal",
                "effective_from": "2026-01-01",
                "components": [
                    {"component_id": component.id, "amount": Decimal("1000")}
                ],
            },
        )
        return str(employee.id)


def test_multi_currency_payroll_preview_and_payslips(client):
    org_id, admin = _context()
    employee_id = _seed_euro_employee(org_id, admin)
    login_admin(client)
    headers = api_headers(client)

    for base, quote, rate in (("EUR", "USD", "1.10"), ("INR", "USD", "0.012")):
        created = client.post(
            "/api/v2/fx/rates",
            headers=headers,
            json={
                "base_currency": base,
                "quote_currency": quote,
                "effective_date": "2026-01-01",
                "rate": rate,
            },
        )
        assert created.status_code == 200, created.text

    run = client.post(
        "/api/v1/payroll-runs",
        headers=headers,
        json={
            "name": "FX run",
            "period_start": "2026-12-01",
            "period_end": "2026-12-31",
            "pay_date": "2026-12-31",
            "frequency": "monthly",
            "currency": "USD",
        },
    )
    assert run.status_code == 201, run.text
    run_id = run.json()["id"]

    preview = client.post(f"/api/v1/payroll-runs/{run_id}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    euro_row = next(
        row for row in preview.json()["employees"] if row["employee_id"] == employee_id
    )
    assert euro_row["source_currency"] == "EUR"
    assert euro_row["fx_rate"] == 1.1
    assert euro_row["fx_path"] == ["EUR", "USD"]
    assert euro_row["gross_pay"] == 1100.0

    processed = client.post(f"/api/v1/payroll-runs/{run_id}/process", headers=headers)
    assert processed.status_code == 200, processed.text

    with session_scope() as db:
        payslip = db.scalar(
            select(Payslip).where(
                Payslip.run_id == UUID(run.json()["id"]), Payslip.employee_id == UUID(employee_id)
            )
        )
        assert payslip is not None
        assert payslip.gross_pay == Decimal("1100.00")
        assert payslip.source_currency == "EUR"
        assert payslip.fx_rate == Decimal("1.10")

    # Same-currency run needs no rate and records an explicit source currency.
    same = client.post(
        "/api/v1/payroll-runs",
        headers=headers,
        json={
            "name": "EUR run",
            "period_start": "2027-01-01",
            "period_end": "2027-01-31",
            "frequency": "monthly",
            "currency": "EUR",
        },
    )
    assert same.status_code == 201, same.text
    same_preview = client.post(
        f"/api/v1/payroll-runs/{same.json()['id']}/preview", headers=headers
    )
    assert same_preview.status_code == 200
    euro_again = next(
        row for row in same_preview.json()["employees"]
        if row["employee_id"] == employee_id
    )
    assert euro_again["source_currency"] == "EUR"
    assert euro_again["fx_rate"] is None
    assert euro_again["gross_pay"] == 1000.0
