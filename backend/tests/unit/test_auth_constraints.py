"""Input-policy regression tests: no SMTP or OAuth changes required."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from auth.service import AuthService
from fastapi import HTTPException


@pytest.mark.parametrize(
    "email",
    ["invalid", "a@", "@example.com", "a@example", "a b@example.com"],
)
def test_signup_rejects_invalid_email_without_contacting_supabase(email):
    with patch("auth.service.anon_client") as client:
        with pytest.raises(HTTPException) as exc:
            AuthService.signup(email, "GoodPass1!")
        assert exc.value.status_code == 400
        client.assert_not_called()


@pytest.mark.parametrize(
    "password",
    ["Ab1!", "abcdefgh1!", "ABCDEFGH1!", "Abcdefgh!", "Abcdefg1", "        "],
)
def test_signup_rejects_weak_password_without_contacting_supabase(password):
    with patch("auth.service.anon_client") as client:
        with pytest.raises(HTTPException) as exc:
            AuthService.signup("new@example.com", password)
        assert exc.value.status_code == 400
        client.assert_not_called()


def test_signup_accepts_strong_password_and_normalizes_email():
    result = SimpleNamespace(user=SimpleNamespace(id="user-id", email="new@example.com"), session=None)
    client = MagicMock()
    client.auth.sign_up.return_value = result
    with patch("auth.service.anon_client", return_value=client):
        response = AuthService.signup("  new@example.com  ", "GoodPass1!")
    assert response["email_confirmation_required"] is True
    assert client.auth.sign_up.call_args.args[0]["email"] == "new@example.com"


def test_password_reset_rejects_weak_password_before_supabase_call():
    with patch("auth.service.anon_client") as client:
        with pytest.raises(HTTPException) as exc:
            AuthService.reset_password("token", "weak")
        assert exc.value.status_code == 400
        client.assert_not_called()


def test_login_does_not_enforce_new_password_policy():
    session = SimpleNamespace(access_token="a", refresh_token="r", expires_in=3600)
    result = SimpleNamespace(session=session, user=SimpleNamespace(id="user-id", email="old@example.com"))
    client = MagicMock()
    client.auth.sign_in_with_password.return_value = result
    with (
        patch("auth.service.anon_client", return_value=client),
        patch("auth.service.require_active_profile", return_value={"role": "user"}),
    ):
        response = AuthService.login("old@example.com", "old-password")
    assert response["access_token"] == "a"
