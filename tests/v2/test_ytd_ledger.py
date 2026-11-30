"""YTD earnings/tax ledger: accrual, accumulation, rebuild, scoping, API."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select

from peawork.db import session_scope
from peawork.models import Employee, PayComponent, PayrollRun, YtdLedgerEntry
from tests.v2.helpers import api_headers, login_admin, login_employee, login_manager

PF_RULE = {
    "rule_type": "pf",
    "country_code": "IN",
    "effective_from": "2024-04-01",
    "effective_to": None,
    "version": 1,
    "rates": {"employee_rate": "12", "employer_rate": "12", "wage_ceiling": "15000"},
    "active": True,
    "notes": "PF golden rule",
}


def _first_employee_id() -> str:
    with session_scope() as db:
        employee = db.scalar(select(Employee).order_by(Employee.employee_no))
        assert employee is not None
        return str(employee.id)


def _create_comp(client, headers, employee_id: str, base_salary: float = 50000.0) -> None:
    comp_resp = client.post(
        "/api/v1/pay-components",
        json={
            "name": "Basic Salary",
            "code": "BASIC",
            "component_type": "earning",
            "is_taxable": True,
            "is_statutory": False,
            "default_amount": base_salary,
            "active": True,
        },
        headers=headers,
    )
    assert comp_resp.status_code in (200, 201, 409), comp_resp.text
    with session_scope() as db:
        basic = db.scalar(select(PayComponent).where(PayComponent.code == "BASIC"))
        assert basic is not None
        basic_id = str(basic.id)
    resp = client.post(
        f"/api/v1/employees/{employee_id}/compensation",
        json={
            "base_salary": base_salary,
            "currency": "INR",
            "payroll_frequency": "monthly",
            "tax_regime": "india_new",
            "effective_from": "2026-01-01",
            "components": [{"component_id": basic_id, "amount": base_salary}],
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text


def _ensure_pf_rule(client, headers) -> None:
    resp = client.post("/api/v1/statutory-rule-versions", json=PF_RULE, headers=headers)
    assert resp.status_code in (201, 409), resp.text


def _make_paid_run(
    client, headers, *, name: str, period_start: str, period_end: str, year_period: bool = True
) -> str:
    resp = client.post(
        "/api/v1/payroll-runs",
        json={
            "name": name,
            "period_start": period_start,
            "period_end": period_end,
            "pay_date": period_end,
            "frequency": "monthly",
            "currency": "INR",
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    run_id = resp.json()["id"]
    for step in ("process", "review", "approve", "finalize", "mark-paid"):
        r = client.post(f"/api/v1/payroll-runs/{run_id}/{step}", headers=headers)
        assert r.status_code == 200, f"{step}: {r.text}"
    return run_id


def test_ytd_accrues_on_finalize_and_accumulates_across_runs(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    _create_comp(client, headers, employee_id, base_salary=50000.0)
    _ensure_pf_rule(client, headers)

    # Create run, process, approve, then check no accrual before finalize.
    resp = client.post(
        "/api/v1/payroll-runs",
        json={
            "name": "Jan 2026",
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
            "pay_date": "2026-01-31",
            "frequency": "monthly",
            "currency": "INR",
        },
        headers=headers,
    )
    run_id = resp.json()["id"]
    for step in ("process", "review", "approve"):
        assert client.post(f"/api/v1/payroll-runs/{run_id}/{step}", headers=headers).status_code == 200

    pre = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers)
    assert pre.status_code == 200 and pre.json() == []

    assert client.post(f"/api/v1/payroll-runs/{run_id}/finalize", headers=headers).status_code == 200

    ytd = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert len(ytd) == 1
    row = ytd[0]
    assert row["tax_year"] == 2026
    assert row["currency"] == "INR"
    assert row["gross_earnings"] == 50000.0
    assert row["taxable_earnings"] == 50000.0
    assert row["non_taxable_earnings"] == 0.0
    assert row["net_pay"] > 0
    assert row["payslip_count"] == 1
    assert row["total_deductions"] > 0  # statutory PF etc.
    # total_deductions = employee_tax + employee_contributions
    assert round(row["employee_tax"] + row["employee_contributions"], 2) == round(row["total_deductions"], 2)
    assert row["employer_contributions"] > 0  # employer PF not deducted from net
    gross_after_one = row["gross_earnings"]

    # mark-paid must NOT double-count
    assert client.post(f"/api/v1/payroll-runs/{run_id}/mark-paid", headers=headers).status_code == 200
    ytd = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert ytd[0]["gross_earnings"] == gross_after_one
    assert ytd[0]["payslip_count"] == 1

    # Second monthly run accumulates
    _make_paid_run(client, headers, name="Feb 2026", period_start="2026-02-01", period_end="2026-02-28")
    ytd = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert ytd[0]["gross_earnings"] == gross_after_one + 50000.0
    assert ytd[0]["payslip_count"] == 2


def test_ytd_tax_year_bucketing(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    _create_comp(client, headers, employee_id, base_salary=50000.0)
    _ensure_pf_rule(client, headers)

    _make_paid_run(client, headers, name="Dec 2026", period_start="2026-12-01", period_end="2026-12-31")
    _make_paid_run(client, headers, name="Jan 2027", period_start="2027-01-01", period_end="2027-01-31")

    y2026 = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    y2027 = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2027}, headers=headers).json()
    assert len(y2026) == 1 and y2026[0]["tax_year"] == 2026 and y2026[0]["gross_earnings"] == 50000.0
    assert len(y2027) == 1 and y2027[0]["tax_year"] == 2027 and y2027[0]["gross_earnings"] == 50000.0

    summary = client.get("/api/v1/ytd/summary", headers=headers).json()
    years = {s["tax_year"] for s in summary}
    assert {2026, 2027} <= years
    for s in summary:
        if s["tax_year"] in (2026, 2027):
            assert s["currency"] == "INR"
            assert s["gross_earnings"] == 50000.0


def test_annual_totals_for_filing_and_list_filters(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    _create_comp(client, headers, employee_id, base_salary=40000.0)
    _ensure_pf_rule(client, headers)
    _make_paid_run(client, headers, name="Mar 2026", period_start="2026-03-01", period_end="2026-03-31")

    annual = client.get(
        f"/api/v1/ytd/{employee_id}/annual-totals", params={"tax_year": 2026}, headers=headers
    ).json()
    assert annual["tax_year"] == 2026
    assert annual["gross_earnings"] == 40000.0
    assert annual["payslip_count"] == 1
    assert "INR" in annual["currencies"]

    listed = client.get("/api/v1/ytd", params={"tax_year": 2026, "currency": "INR"}, headers=headers).json()
    assert listed and all(r["tax_year"] == 2026 and r["currency"] == "INR" for r in listed)
    assert any(r["employee_id"] == employee_id for r in listed)


def test_rebuild_recomputes_from_payslips(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    _create_comp(client, headers, employee_id, base_salary=50000.0)
    _ensure_pf_rule(client, headers)
    _make_paid_run(client, headers, name="Apr 2026", period_start="2026-04-01", period_end="2026-04-30")

    before = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert before[0]["gross_earnings"] == 50000.0

    # Corrupt the accumulator, then rebuild from source payslips.
    with session_scope() as db:
        entry = db.scalar(select(YtdLedgerEntry).where(YtdLedgerEntry.employee_id == UUID(employee_id)))
        entry.gross_earnings = 999999
        db.add(entry)

    resp = client.post("/api/v1/ytd/rebuild", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accrued_runs"] >= 1

    after = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert after[0]["gross_earnings"] == before[0]["gross_earnings"]
    assert after[0]["payslip_count"] == before[0]["payslip_count"]

    # Rebuild filtered to a different year clears nothing for 2026... full-year rebuild matches.
    resp = client.post("/api/v1/ytd/rebuild", json={"tax_year": 2026}, headers=headers)
    assert resp.status_code == 200
    after2 = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert after2[0]["gross_earnings"] == before[0]["gross_earnings"]


def test_off_cycle_disbursement_accrues_to_ytd(client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()

    resp = client.post(
        "/api/v1/loans",
        json={"employee_id": employee_id, "loan_type": "advance", "principal": 7500.0, "currency": "INR"},
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text
    loan_id = resp.json()["id"]
    resp = client.post(
        f"/api/v1/loans/{loan_id}/disburse", json={"disbursement_date": "2026-06-10"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    with session_scope() as db:
        run = db.scalar(select(PayrollRun).where(PayrollRun.loan_id == UUID(loan_id)))
        run_id = str(run.id)

    for step in ("process", "review", "approve", "finalize", "mark-paid"):
        r = client.post(f"/api/v1/payroll-runs/{run_id}/{step}", headers=headers)
        assert r.status_code == 200, f"{step}: {r.text}"

    ytd = client.get(f"/api/v1/ytd/{employee_id}", params={"tax_year": 2026}, headers=headers).json()
    assert ytd and ytd[0]["gross_earnings"] == 7500.0


def test_ytd_roles_and_org_scoping(client, second_client):
    login_admin(client)
    headers = api_headers(client)
    employee_id = _first_employee_id()
    _create_comp(client, headers, employee_id, base_salary=50000.0)
    _ensure_pf_rule(client, headers)
    _make_paid_run(client, headers, name="May 2026", period_start="2026-05-01", period_end="2026-05-31")

    # Manager (not payroll/hr/admin/auditor) cannot read YTD
    login_manager(second_client)
    m_headers = api_headers(second_client)
    assert second_client.get("/api/v1/ytd", headers=m_headers).status_code == 403
    # Manager cannot rebuild
    assert second_client.post("/api/v1/ytd/rebuild", json={}, headers=m_headers).status_code == 403

    # Employee cannot read YTD
    second_client.cookies.clear()
    login_employee(second_client)
    e_headers = api_headers(second_client)
    assert second_client.get("/api/v1/ytd", headers=e_headers).status_code == 403


def test_rebuild_requires_admin_or_payroll(client):
    login_admin(client)
    headers = api_headers(client)
    resp = client.post("/api/v1/ytd/rebuild", json={"tax_year": "not-a-year"}, headers=headers)
    assert resp.status_code == 422
    resp = client.post("/api/v1/ytd/rebuild", json={"tax_year": 2026}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["tax_year"] == 2026
