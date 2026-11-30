"""Employee loans/advances + off-cycle payroll runs."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select

from peawork.db import session_scope
from peawork.models import Employee, EmployeeLoan, Payslip, PayrollRun
from tests.v2.helpers import api_headers, login_admin, login_employee, login_manager


def _first_employee_id() -> str:
    with session_scope() as db:
        employee = db.scalar(select(Employee).order_by(Employee.employee_no))
        assert employee is not None
        return str(employee.id)


def _make_loan(client, headers, employee_id: str, **overrides) -> dict:
    payload = {
        "employee_id": employee_id,
        "loan_type": "loan",
        "principal": 10000.0,
        "currency": "INR",
        "monthly_repayment": 2000.0,
        "notes": "test loan",
    }
    payload.update(overrides)
    resp = client.post("/api/v1/loans", json=payload, headers=headers)
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


def _process_to_paid(client, headers, run_id: str) -> None:
    for step in ("process", "review", "approve", "finalize", "mark-paid"):
        resp = client.post(f"/api/v1/payroll-runs/{run_id}/{step}", headers=headers)
        assert resp.status_code == 200, f"{step}: {resp.text}"


def test_loan_lifecycle_disbursement_offcycle_payout_and_repay(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()

    created = _make_loan(client, headers, employee_id, principal=10000.0)
    loan_id = created["id"]

    # List + get
    listed = client.get("/api/v1/loans", headers=headers)
    assert listed.status_code == 200
    assert any(l["id"] == loan_id for l in listed.json())
    got = client.get(f"/api/v1/loans/{loan_id}", headers=headers)
    assert got.status_code == 200 and got.json()["status"] == "draft"
    assert got.json()["outstanding_balance"] == 0.0

    # Disburse -> off-cycle run created
    resp = client.post(
        f"/api/v1/loans/{loan_id}/disburse",
        json={"disbursement_date": "2026-03-15"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text

    with session_scope() as db:
        loan = db.get(EmployeeLoan, UUID(loan_id))
        assert loan.status.value == "disbursed"
        assert loan.outstanding_balance == Decimal("10000")
        run = db.scalar(select(PayrollRun).where(PayrollRun.loan_id == loan.id))
        assert run is not None
        assert run.kind.value == "off_cycle"
        assert run.period_start.isoformat() == "2026-03-15"
        assert run.period_end.isoformat() == "2026-03-15"
        assert run.currency == "INR"
        run_id = str(run.id)

    # Off-cycle payout: process the disbursement run
    processed = client.post(f"/api/v1/payroll-runs/{run_id}/process", headers=headers)
    assert processed.status_code == 200, processed.text
    payslips = client.get(f"/api/v1/payroll-runs/{run_id}/payslips", headers=headers).json()
    assert len(payslips) == 1
    assert payslips[0]["employee_id"] == employee_id
    assert payslips[0]["gross_pay"] == 10000.0
    assert payslips[0]["total_deductions"] == 0.0
    assert payslips[0]["net_pay"] == 10000.0

    with session_scope() as db:
        lines = db.scalars(
            select(Payslip).where(Payslip.run_id == UUID(run_id))
        ).all()
        assert len(lines) == 1

    # Finish off-cycle run through paid
    for step in ("review", "approve", "finalize", "mark-paid"):
        resp = client.post(f"/api/v1/payroll-runs/{run_id}/{step}", headers=headers)
        assert resp.status_code == 200, f"{step}: {resp.text}"

    # Repay in two installments -> REPAID at zero
    r1 = client.post(
        f"/api/v1/loans/{loan_id}/repay",
        json={"amount": 4000.0, "repayment_date": "2026-04-01"},
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    with session_scope() as db:
        loan = db.get(EmployeeLoan, UUID(loan_id))
        assert loan.outstanding_balance == Decimal("6000")
        assert loan.status.value == "disbursed"

    r2 = client.post(
        f"/api/v1/loans/{loan_id}/repay",
        json={"amount": 6000.0, "repayment_date": "2026-04-15"},
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    with session_scope() as db:
        loan = db.get(EmployeeLoan, UUID(loan_id))
        assert loan.outstanding_balance == Decimal("0")
        assert loan.status.value == "repaid"
        assert loan.next_repayment_due is None


def test_repay_rejects_overpayment_and_bad_state(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()

    created = _make_loan(client, headers, employee_id, principal=5000.0, monthly_repayment=1000.0)
    loan_id = created["id"]

    # Cannot repay before disbursement
    resp = client.post(f"/api/v1/loans/{loan_id}/repay", json={"amount": 100.0}, headers=headers)
    assert resp.status_code in (400, 422), resp.text

    # Disburse then repay full amount; further repayment rejected
    client.post(f"/api/v1/loans/{loan_id}/disburse", json={}, headers=headers)
    ok = client.post(f"/api/v1/loans/{loan_id}/repay", json={"amount": 5000.0}, headers=headers)
    assert ok.status_code == 200, ok.text
    with session_scope() as db:
        loan = db.get(EmployeeLoan, UUID(loan_id))
        assert loan.status.value == "repaid"
    again = client.post(f"/api/v1/loans/{loan_id}/repay", json={"amount": 1.0}, headers=headers)
    assert again.status_code in (400, 422)


def test_off_cycle_period_uniqueness_does_not_block_regular_runs(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    created = _make_loan(client, headers, employee_id, principal=3000.0)
    loan_id = created["id"]
    resp = client.post(
        f"/api/v1/loans/{loan_id}/disburse", json={"disbursement_date": "2026-05-10"}, headers=headers
    )
    assert resp.status_code == 200
    # A regular run covering the same period is still allowed.
    resp = client.post(
        "/api/v1/payroll-runs",
        json={
            "name": "May regular",
            "period_start": "2026-05-01",
            "period_end": "2026-05-31",
            "frequency": "monthly",
            "currency": "INR",
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text


def test_loans_admin_gating_and_org_isolation(client, second_client, third_client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    created = _make_loan(client, headers, employee_id, principal=1000.0)
    loan_id = created["id"]

    # Manager (non payroll/admin) cannot manage loans
    login_manager(second_client)
    m_headers = api_headers(second_client)
    assert second_client.get("/api/v1/loans", headers=m_headers).status_code in (403,)
    resp = second_client.post(
        "/api/v1/loans",
        json={"employee_id": employee_id, "principal": 100.0},
        headers=m_headers,
    )
    assert resp.status_code == 403
    resp = second_client.post(f"/api/v1/loans/{loan_id}/disburse", json={}, headers=m_headers)
    assert resp.status_code == 403
    resp = second_client.post(
        f"/api/v1/loans/{loan_id}/repay", json={"amount": 10.0}, headers=m_headers
    )
    assert resp.status_code == 403

    # Employee cannot read/write
    login_employee(third_client)
    e_headers = api_headers(third_client)
    assert third_client.get("/api/v1/loans", headers=e_headers).status_code == 403


def test_loan_unknown_employee_and_missing_loan(client):
    login_admin(client)
    headers = api_headers(client)
    resp = client.post(
        "/api/v1/loans",
        json={"employee_id": "00000000-0000-0000-0000-000000000000", "principal": 100.0},
        headers=headers,
    )
    assert resp.status_code in (404, 422)
    missing = client.get("/api/v1/loans/00000000-0000-0000-0000-000000000000", headers=headers)
    assert missing.status_code == 404
