"""Unit tests for auth routes guarding OAuth cookies and redirect security."""

from unittest.mock import patch

from core.config import settings
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_google_login_cookie_has_secure_flag():
    with patch("auth.service.AuthService.get_google_auth_url") as mock_auth_url:
        mock_auth_url.return_value = {
            "url": "https://accounts.google.com/o/oauth2/auth",
            "code_verifier": "mock-code-verifier",
        }
        res = client.get("/auth/google")
        assert res.status_code == 200
        # Cookie verification
        set_cookie_header = res.headers.get("set-cookie", "")
        assert "oauth_code_verifier=mock-code-verifier" in set_cookie_header
        assert "HttpOnly" in set_cookie_header
        assert "SameSite=lax" in set_cookie_header or "samesite=lax" in set_cookie_header.lower()
        if settings.COOKIE_SECURE:
            assert "secure" in set_cookie_header.lower()


def test_google_callback_get_redirects_safely_to_frontend():
    res = client.get(
        "/auth/callback",
        params={"code": "valid_code_abc", "error": None},
        follow_redirects=False,
    )
    assert res.status_code == 307
    location = res.headers["location"]
    assert location.startswith(f"{settings.FRONTEND_URL}/auth/callback?")
    assert "code=valid_code_abc" in location


def test_google_callback_get_handles_error_params_safely():
    res = client.get(
        "/auth/callback",
        params={"error": "access_denied", "error_description": "User cancelled"},
        follow_redirects=False,
    )
    assert res.status_code == 307
    location = res.headers["location"]
    assert location.startswith(f"{settings.FRONTEND_URL}/auth/callback?")
    assert "error=access_denied" in location
    assert "error_description=User+cancelled" in location or "error_description=User%20cancelled" in location


def test_google_callback_get_no_params():
    res = client.get("/auth/callback", follow_redirects=False)
    assert res.status_code == 307
    assert res.headers["location"] == f"{settings.FRONTEND_URL}/auth/callback"


def test_google_auth_url_pkce_decoupled_from_private_storage():
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlparse

    from auth.service import AuthService

    with (
        patch("core.supabase.is_supabase_configured", return_value=True),
        patch("core.supabase.SUPABASE_URL", "https://example.supabase.co"),
    ):
        result = AuthService.get_google_auth_url(redirect_to="http://localhost:5173/auth/callback")

    assert "google_auth_url" in result
    assert "code_verifier" in result
    verifier = result["code_verifier"]
    assert 43 <= len(verifier) <= 128

    parsed = urlparse(result["google_auth_url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "example.supabase.co"
    assert parsed.path == "/auth/v1/authorize"

    qs = parse_qs(parsed.query)
    assert qs["provider"] == ["google"]
    assert qs["redirect_to"] == ["http://localhost:5173/auth/callback"]
    assert qs["code_challenge_method"] == ["s256"]

    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    )
    assert qs["code_challenge"] == [expected_challenge]


def test_verify_access_token_caches_and_invalidates_on_logout():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import core.supabase as supa_core

    supa_core.clear_token_cache()
    mock_client = MagicMock()
    mock_client.auth.get_user.return_value = SimpleNamespace(
        user=SimpleNamespace(id="00000000-0000-0000-0000-000000000123", email="cached@example.com")
    )

    with patch("core.supabase.anon_client", return_value=mock_client):
        u1 = supa_core.verify_access_token("opaque-access-token")
        u2 = supa_core.verify_access_token("opaque-access-token")
        assert u1.id == "00000000-0000-0000-0000-000000000123"
        assert u2.email == "cached@example.com"
        assert mock_client.auth.get_user.call_count == 1

        # Logout invalidates cached token so next check calls GoTrue again
        res = client.post("/auth/logout", headers={"Authorization": "Bearer opaque-access-token"})
        assert res.status_code == 200

        supa_core.verify_access_token("opaque-access-token")
        assert mock_client.auth.get_user.call_count == 2


def test_verify_access_token_does_not_cache_past_jwt_exp():
    import base64
    import json
    import time
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import core.supabase as supa_core

    supa_core.clear_token_cache()
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    expired_payload = (
        base64.urlsafe_b64encode(json.dumps({"sub": "u-exp", "exp": int(time.time()) - 10}).encode())
        .decode()
        .rstrip("=")
    )
    expired_jwt = f"{header}.{expired_payload}.sig"

    mock_client = MagicMock()
    mock_client.auth.get_user.return_value = SimpleNamespace(
        user=SimpleNamespace(id="00000000-0000-0000-0000-000000000124", email="exp@example.com")
    )

    with patch("core.supabase.anon_client", return_value=mock_client):
        supa_core.verify_access_token(expired_jwt)
        supa_core.verify_access_token(expired_jwt)
        assert mock_client.auth.get_user.call_count == 2


def test_verify_access_token_uses_local_hs256_when_jwt_secret_set(monkeypatch):
    import time

    import core.supabase as supa_core
    import jwt

    supa_core.clear_token_cache()
    secret = "super-secret-jwt-key-for-local-verification-test"
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
    monkeypatch.setattr(supa_core, "SUPABASE_URL", "https://example.supabase.co")

    token = jwt.encode(
        {
            "sub": "00000000-0000-0000-0000-000000000999",
            "email": "local@example.com",
            "aud": "authenticated",
            "role": "authenticated",
            "iss": "https://example.supabase.co/auth/v1",
            "exp": int(time.time()) + 300,
        },
        secret,
        algorithm="HS256",
    )

    # Ensure no outbound GoTrue client call is made when local JWT signature & claims succeed
    with patch("core.supabase.create_client", side_effect=AssertionError("GoTrue client should not be created")):
        user = supa_core.verify_access_token(token)
        assert user is not None
        assert user.id == "00000000-0000-0000-0000-000000000999"
        assert user.email == "local@example.com"


def test_verify_access_token_rejects_invalid_claims_locally(monkeypatch):
    import time

    import core.supabase as supa_core
    import jwt

    supa_core.clear_token_cache()
    secret = "super-secret-jwt-key-for-local-verification-test"
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
    monkeypatch.setattr(supa_core, "SUPABASE_URL", "https://example.supabase.co")

    base_claims = {
        "sub": "00000000-0000-0000-0000-000000000999",
        "email": "local@example.com",
        "aud": "authenticated",
        "role": "authenticated",
        "iss": "https://example.supabase.co/auth/v1",
        "exp": int(time.time()) + 300,
    }

    bad_payloads = [
        {**base_claims, "aud": "wrong-audience"},
        {**base_claims, "iss": "https://evil.example.com/auth/v1"},
        {**base_claims, "role": "anon"},
        {k: v for k, v in base_claims.items() if k != "exp"},
    ]

    with patch(
        "core.supabase.create_client", side_effect=AssertionError("GoTrue should not be queried on claim failure")
    ):
        for claims in bad_payloads:
            bad_tok = jwt.encode(claims, secret, algorithm="HS256")
            assert supa_core.verify_access_token(bad_tok) is None
