from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from auth import service
from fastapi.testclient import TestClient
from main import app
from routes import auth

EMAIL = "member@example.org"
PASSWORD = "Example4!"
CREDENTIALS = {"email": EMAIL, "password": PASSWORD}


@pytest.fixture
def api(monkeypatch):
    provider = Mock()
    monkeypatch.setattr(service, "anon_client", lambda: SimpleNamespace(auth=provider))
    monkeypatch.setattr(service, "require_active_profile", lambda uid: {"role": "user"})
    return TestClient(app), provider


@pytest.fixture
def session():
    return SimpleNamespace(
        user=SimpleNamespace(id="member", email=EMAIL),
        session=SimpleNamespace(access_token="access", refresh_token="refresh", expires_in=3600),
    )


def test_register_named_account(api, session):
    client, provider = api
    provider.sign_up.return_value = session
    response = client.post("/auth/signup", json={**CREDENTIALS, "name": "Ada"})
    assert response.status_code == 200
    assert response.json()["email_confirmation_required"] is False
    assert provider.sign_up.call_args.args[0]["options"]["data"] == {"name": "Ada", "full_name": "Ada"}


@pytest.mark.parametrize(
    ("endpoint", "method", "body", "status"),
    [
        ("signup", "sign_up", CREDENTIALS, 400),
        ("login", "sign_in_with_password", CREDENTIALS, 401),
        ("google/callback", "exchange_code_for_session", {"code": "code"}, 400),
        ("refresh", "refresh_session", {"refresh_token": "refresh"}, 401),
    ],
)
@pytest.mark.parametrize("failure", ["empty", "exception"])
def test_provider_failures_do_not_issue_cookies(api, endpoint, method, body, status, failure):
    client, provider = api
    operation = getattr(provider, method)
    if failure == "empty":
        operation.return_value = SimpleNamespace(user=None, session=None)
    else:
        operation.side_effect = RuntimeError("provider offline")
    response = client.post(f"/auth/{endpoint}", json=body)
    assert response.status_code == status
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("endpoint", ["login", "google/callback", "refresh"])
def test_successful_session_sets_both_cookies(api, session, endpoint):
    client, provider = api
    provider.sign_in_with_password.return_value = session
    provider.exchange_code_for_session.return_value = session
    provider.refresh_session.return_value = session
    client.cookies.set("oauth_code_verifier", "proof")
    client.cookies.set("refresh_token", "old")
    payload = {"login": CREDENTIALS, "google/callback": {"code": "code"}, "refresh": None}[endpoint]
    response = client.post(f"/auth/{endpoint}", json=payload)
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "user"
    assert response.cookies["access_token"] == "access"
    assert response.cookies["refresh_token"] == "refresh"
    if endpoint == "google/callback":
        provider.exchange_code_for_session.assert_called_once_with({"auth_code": "code", "code_verifier": "proof"})
    if endpoint == "refresh":
        provider.refresh_session.assert_called_once_with("old")


def test_refresh_requires_token(api):
    client, provider = api
    assert client.post("/auth/refresh").status_code == 401
    provider.refresh_session.assert_not_called()


@pytest.mark.parametrize("failed", [True, False])
def test_password_reset_email_uses_requested_redirect(api, failed):
    client, provider = api
    if failed:
        provider.reset_password_for_email.side_effect = RuntimeError("unavailable")
    url = "https://example.org/reset"
    response = client.post("/auth/forgot-password", json={"email": EMAIL, "redirect_to": url})
    assert response.status_code == (400 if failed else 200)
    provider.reset_password_for_email.assert_called_once_with(EMAIL, options={"redirect_to": url})


@pytest.mark.parametrize("token_source", ["header", "cookie", "missing", "expired", "update_error"])
def test_reset_resolves_token_and_invalidates_cache(api, session, monkeypatch, token_source):
    client, provider = api
    monkeypatch.setitem(app.dependency_overrides, auth.get_current_user, lambda: session.user)
    admin = Mock()
    clear = Mock()
    monkeypatch.setattr(service, "admin", admin)
    monkeypatch.setattr(auth, "clear_token_cache", clear)
    provider.get_user.return_value = session if token_source != "expired" else None
    if token_source == "update_error":
        admin.auth.admin.update_user_by_id.side_effect = RuntimeError("update failed")
    headers = {}
    if token_source == "cookie":
        client.cookies.set("access_token", "reset")
    elif token_source != "missing":
        headers["Authorization"] = "Bearer reset"
    response = client.post("/auth/reset-password", headers=headers, json={"new_password": PASSWORD})
    assert response.status_code == {"missing": 401, "expired": 401, "update_error": 400}.get(token_source, 200)
    if response.is_success:
        admin.auth.admin.update_user_by_id.assert_called_once_with("member", {"password": PASSWORD})
        clear.assert_called_once_with(token="reset")
    else:
        clear.assert_not_called()
