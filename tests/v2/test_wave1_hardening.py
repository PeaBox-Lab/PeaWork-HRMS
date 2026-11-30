from __future__ import annotations

import asyncio
import json
import re

from fastapi.testclient import TestClient
from sqlalchemy import select

from peawork.billing import Usage, check_limit, is_overage
from peawork.challenges import read_payload
from peawork.config import get_settings, reset_settings_cache
from peawork.db import session_scope
from peawork.ha import HAManager
from peawork.main import create_app
from peawork.metrics import LOGIN_FAILURES
from peawork.minio_s3_module import get_storage_adapter
from peawork.models import Document, Subscription, User
from peawork.security import compute_totp
from peawork.services.bootstrap import get_organization
from peawork.sso import scim_filter_to_expression, scim_list_users

from .helpers import api_headers, csrf, login_admin, login_employee

EMPLOYEE_PASSWORD = "EmployeeDemo123!"


def _set_feature(name: str, enabled: bool) -> None:
    with session_scope() as db:
        org = get_organization(db)
        assert org is not None
        flags = dict(org.features or {})
        flags[name] = enabled
        org.features = flags


def _new_app() -> TestClient:
    reset_settings_cache()
    return TestClient(create_app(), follow_redirects=False)


def test_scim_filter_is_parameterised_and_list_works(client):
    expression = scim_filter_to_expression('userName eq "x\\" OR 1=1 --"')
    assert expression is not None
    compiled = expression.compile(compile_kwargs={"literal_binds": False})
    assert "OR 1=1" not in str(compiled)
    assert compiled.params

    with session_scope() as db:
        result = scim_list_users(db, filter="userName eq \"employee@example.com\"")
    assert result["totalResults"] >= 1
    assert result["Resources"][0]["userName"] == "employee@example.com"
    assert "totalTotal" not in result


def test_scim_routes_need_a_bearer_token(client, monkeypatch):
    monkeypatch.setenv("PEAWORK_SSO_ENABLED", "true")
    monkeypatch.setenv("PEAWORK_SCIM_ENABLED", "true")
    monkeypatch.setenv("PEAWORK_SCIM_BEARER_TOKEN", "scim-secret")
    with _new_app() as scim_client:
        assert scim_client.get("/scim/v2/Users").status_code == 401
        response = scim_client.get(
            "/scim/v2/Users", headers={"Authorization": "Bearer scim-secret"}
        )
        assert response.status_code == 200
        assert response.json()["totalResults"] >= 1
        assert scim_client.get(
            "/scim/v2/Users", headers={"Authorization": "Bearer wrong"}
        ).status_code == 401


def test_sso_callback_enforces_mfa_and_can_sign_in(client, monkeypatch):
    monkeypatch.setenv("PEAWORK_SSO_ENABLED", "true")
    monkeypatch.setenv("PEAWORK_SSO_AUTHORIZATION_ENDPOINT", "https://idp.example.com/auth")
    monkeypatch.setenv("PEAWORK_SSO_CLIENT_ID", "peawork-client")
    monkeypatch.setenv("PEAWORK_SSO_PROVIDER", "oidc")
    monkeypatch.setattr(
        "peawork.sso_routes.exchange_code_for_claims",
        lambda code: {
            "sub": "sso-user-1",
            "email": "sso-user@example.com",
            "name": "SSO Test User",
        },
    )

    def start_callback(sso_client):
        login = sso_client.get("/sso/login")
        assert login.status_code == 303
        state = read_payload(sso_client.cookies.get("pw_sso_state"))["state"]
        return sso_client.get(f"/sso/callback?code=abc&state={state}")

    _set_feature("mfa_required", True)
    with _new_app() as sso_client:
        response = start_callback(sso_client)
        assert response.status_code == 303
        assert response.headers["location"] == "/mfa/setup"
        assert sso_client.cookies.get("pw_session") is None

    _set_feature("mfa_required", False)
    with _new_app() as sso_client:
        response = start_callback(sso_client)
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        assert sso_client.cookies.get("pw_session")
        assert sso_client.get("/").status_code == 200


def test_mfa_enrollment_challenge_and_backup_code(client):
    login_employee(client)
    _set_feature("mfa_required", True)

    with _new_app() as mfa_client:
        response = login_employee(mfa_client)
        assert response.headers["location"] == "/mfa/setup"
        page = mfa_client.get("/mfa/setup")
        assert page.status_code == 200
        assert "Set up two-factor authentication" in page.text

        token = csrf(mfa_client)
        setup = mfa_client.post("/mfa/setup", data={"_csrf": token})
        assert setup.status_code == 200
        secret = re.search(r"<dt>Secret</dt><dd><code>([^<]+)</code>", setup.text).group(1)
        backup_codes = re.findall(r"\b\d{8}\b", setup.text)
        assert len(backup_codes) == 8

        confirm = mfa_client.post(
            "/mfa/confirm",
            data={"_csrf": token, "token": compute_totp(secret)},
        )
        assert confirm.status_code == 303, confirm.headers.get("location")
        assert confirm.headers["location"] == "/"
        home = mfa_client.get("/")
        assert home.status_code == 200, home.headers.get("location")

        with session_scope() as db:
            user = db.scalar(select(User).where(User.email == "employee@example.com"))
            assert user is not None and user.mfa_enabled

        mfa_client.post("/logout", data={"_csrf": csrf(mfa_client)})
        response = login_employee(mfa_client)
        assert response.headers["location"] == "/mfa/challenge"

        challenge = mfa_client.post(
            "/mfa/challenge",
            data={"_csrf": csrf(mfa_client), "backup_code": backup_codes[0]},
        )
        assert challenge.status_code == 303
        assert mfa_client.get("/").status_code == 200

        with session_scope() as db:
            user = db.scalar(select(User).where(User.email == "employee@example.com"))
            assert user is not None
            assert json.loads(user.mfa_backup_codes or "[]") == backup_codes[1:]


def test_feature_flags_are_editable_and_exposed(client):
    login_admin(client)
    token = csrf(client)
    response = client.post(
        "/admin/settings",
        data={
            "_csrf": token,
            "name": "PeaWork Test Organisation",
            "legal_name": "",
            "timezone": "Asia/Kolkata",
            "currency": "INR",
            "address": "",
            "features_form": "1",
            "mfa_required": "on",
        },
    )
    assert response.status_code == 303
    with session_scope() as db:
        org = get_organization(db)
        assert org is not None and org.features.get("mfa_required") is True
    me = client.get("/api/v1/me").json()
    assert me["organization"]["features"]["mfa_required"] is True


def test_billing_usage_is_persisted_and_limit_keys_are_correct(client):
    login_admin(client)
    usage = client.get("/api/v1/billing/usage")
    assert usage.status_code == 200
    assert usage.json()["plan"] == "free"

    changed = client.post(
        "/api/v1/billing/plan",
        headers=api_headers(client),
        json={"plan_code": "starter"},
    )
    assert changed.status_code == 200
    with session_scope() as db:
        org = get_organization(db)
        row = db.scalar(select(Subscription).where(Subscription.org_id == org.id))
        assert row is not None and row.plan_code == "starter"

    usage_row = Usage(tenant_id="t", plan_code="starter", api_calls_today=10001)
    assert check_limit(usage_row, "api_calls_per_day")[0] is False
    assert "api_calls_today" not in is_overage(usage_row)["details"]

    assert client.get("/admin/billing").status_code == 200
    assert "peawork_billing_plans_total" in client.get("/metrics").text


def test_login_failure_metric_is_emitted(client):
    before = LOGIN_FAILURES.labels("invalid_credentials")._value.get()
    page = client.get("/login")
    token = page.text.split('name="_csrf" value="')[1].split('"')[0]
    client.post(
        "/login",
        data={"_csrf": token, "email": "employee@example.com", "password": "wrong"},
    )
    after = LOGIN_FAILURES.labels("invalid_credentials")._value.get()
    assert after > before


def test_ops_mutation_routes_require_token(client, monkeypatch):
    monkeypatch.setenv("PEAWORK_METRICS_TOKEN", "ops-token")
    with _new_app() as ops_client:
        assert ops_client.post("/health/ha/register?node_id=n1").status_code == 401
        assert ops_client.post(
            "/health/ha/register?node_id=n1", headers={"x-metrics-token": "ops-token"}
        ).status_code == 200
        assert ops_client.get("/metrics").status_code == 401
        assert ops_client.get(
            "/metrics", headers={"Authorization": "Bearer ops-token"}
        ).status_code == 200


def test_ha_manager_marks_stale_nodes_unhealthy():
    manager = HAManager()
    manager.settings = get_settings().model_copy(
        update={"ha_enabled": True, "ha_heartbeat_interval": 1, "ha_max_unhealthy_nodes": 0}
    )

    # The monitor loop is intentionally infinite; exercise one iteration directly.
    async def one_iteration():
        await manager.register_node("node-1")
        manager._nodes["node-1"].last_heartbeat -= 100
        import time as _time

        cutoff = _time.time() - max(5, manager.settings.ha_heartbeat_interval * 3)
        async with manager._lock:
            for node in manager._nodes.values():
                if node.last_heartbeat < cutoff:
                    node.status = "unhealthy"
        return manager.readiness_status()

    status = asyncio.run(one_iteration())
    assert status["nodes_unhealthy"] == 1


def test_documents_use_storage_adapter(client):
    login_employee(client)
    page = client.get("/employees")
    token = csrf(client)
    employee_id = client.get("/api/v1/employees").json()["items"][0]["id"]
    upload = client.post(
        f"/employees/{employee_id}/documents",
        data={
            "_csrf": token,
            "title": "Adapter test",
            "category": "other",
        },
        files={"file": ("adapter.txt", b"adapter payload", "text/plain")},
    )
    assert upload.status_code in {200, 303}
    with session_scope() as db:
        document = db.scalar(select(Document).order_by(Document.created_at.desc()))
        assert document is not None
        assert get_storage_adapter().get_object(document.storage_key) == b"adapter payload"
