import base64
import hashlib
import logging
import re
import secrets
import string
from typing import Any
from urllib.parse import urlencode

import core.supabase as supabase_core
from core.config import settings
from core.supabase import admin, anon_client, require_active_profile
from fastapi import HTTPException

logger = logging.getLogger(__name__)


# Keep password checks on signup and password reset, not on login: existing
# accounts must remain able to sign in with their current passwords.
def _validate_new_password(password: str) -> None:
    if (
        len(password) < 8
        or not any(ch.islower() for ch in password)
        or not any(ch.isupper() for ch in password)
        or not any(ch.isdigit() for ch in password)
        or not any(ch in string.punctuation for ch in password)
    ):
        raise HTTPException(
            status_code=400,
            detail="Password must be at least 8 characters and include uppercase, lowercase, a number, and a symbol.",
        )


def _validate_signup_email(email: str) -> str:
    normalized = email.strip()
    if len(normalized) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", normalized):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    return normalized


def _generate_pkce_pair(length: int = 64) -> tuple[str, str]:
    """Generate an RFC 7636 S256 PKCE code_verifier and code_challenge pair."""
    charset = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(secrets.choice(charset) for _ in range(length))
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class AuthService:
    @staticmethod
    def signup(email: str, password: str, name: str | None = None) -> dict[str, Any]:
        email = _validate_signup_email(email)
        _validate_new_password(password)
        payload: dict[str, Any] = {"email": email, "password": password}
        if name:
            payload["options"] = {"data": {"name": name, "full_name": name}}
        try:
            res = anon_client().auth.sign_up(payload)  # type: ignore[arg-type]
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))
        if res.user is None:
            raise HTTPException(status_code=400, detail="Signup failed")
        return {
            "message": "User registered successfully",
            "user": {"id": res.user.id, "email": res.user.email},
            "email_confirmation_required": res.session is None,
        }

    @staticmethod
    def login(email: str, password: str) -> dict[str, Any]:
        try:
            res = anon_client().auth.sign_in_with_password({"email": email, "password": password})
        except Exception as e:
            logger.warning("Supabase login failed for %s: %s", email, e)
            raise HTTPException(status_code=401, detail="Invalid Email or Password")
        if not res.session or not res.user:
            logger.warning("Supabase sign-in succeeded but returned no session for %s", email)
            raise HTTPException(status_code=401, detail="Invalid Email or Password")
        profile = require_active_profile(str(res.user.id))
        return {
            "access_token": res.session.access_token,
            "refresh_token": res.session.refresh_token,
            "expires_in": res.session.expires_in,
            "token_type": "bearer",
            "user": {"id": res.user.id, "email": res.user.email, "role": profile["role"]},
        }

    @staticmethod
    def get_google_auth_url(redirect_to: str | None = None) -> dict[str, str]:
        target_redirect = redirect_to or f"{settings.FRONTEND_URL}/auth/callback"
        if not supabase_core.is_supabase_configured() or not supabase_core.SUPABASE_URL:
            raise HTTPException(
                status_code=500,
                detail="Supabase authentication is not configured on this server.",
            )
        try:
            code_verifier, code_challenge = _generate_pkce_pair()
            query = urlencode(
                {
                    "provider": "google",
                    "redirect_to": target_redirect,
                    "code_challenge": code_challenge,
                    "code_challenge_method": "s256",
                }
            )
            base_url = supabase_core.SUPABASE_URL.rstrip("/")
            return {
                "google_auth_url": f"{base_url}/auth/v1/authorize?{query}",
                "code_verifier": code_verifier,
            }
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    @staticmethod
    def exchange_code_for_session(code: str, code_verifier: str | None = None) -> dict[str, Any]:
        """Exchange OAuth auth code (returned in callback) for user session tokens."""
        try:
            params: dict[str, Any] = {"auth_code": code}
            if code_verifier:
                params["code_verifier"] = code_verifier
            res = anon_client().auth.exchange_code_for_session(params)  # type: ignore[typeddict-item,arg-type]
            if not res or not res.session or not res.user:
                raise HTTPException(status_code=400, detail="Failed to exchange authorization code")
            profile = require_active_profile(str(res.user.id))
            return {
                "access_token": res.session.access_token,
                "refresh_token": res.session.refresh_token,
                "expires_in": res.session.expires_in,
                "token_type": "bearer",
                "user": {"id": res.user.id, "email": res.user.email, "role": profile["role"]},
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Google authentication exchange failed: {str(e)}")

    @staticmethod
    def forgot_password(email: str, redirect_to: str | None = None) -> dict[str, Any]:
        """Send password reset email to user."""
        target_redirect = redirect_to or f"{settings.FRONTEND_URL}/reset-password"
        try:
            anon_client().auth.reset_password_for_email(email, options={"redirect_to": target_redirect})
            return {"message": "Password reset instructions sent to your email."}
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    @staticmethod
    def reset_password(token: str, new_password: str) -> dict[str, Any]:
        """Update password for the authenticated user using token/session."""
        _validate_new_password(new_password)
        try:
            client = anon_client()
            # Set the current user session using the token to allow updating password
            res = client.auth.get_user(token)
            if not res or not res.user:
                raise HTTPException(status_code=401, detail="Invalid or expired reset token")

            # Use admin client to safely update the user password by ID
            admin.auth.admin.update_user_by_id(str(res.user.id), {"password": new_password})
            return {"message": "Password has been successfully reset. You can now log in."}
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Password reset failed for user %s: %s", getattr(res, "user", None), e, exc_info=True)
            raise HTTPException(status_code=400, detail=f"Password reset failed: {str(e)}")

    @staticmethod
    def refresh_session(refresh_token: str) -> dict[str, Any]:
        """Obtain a new access token using a valid refresh token."""
        try:
            res = anon_client().auth.refresh_session(refresh_token)
            if not res or not res.session or not res.user:
                raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
            profile = require_active_profile(str(res.user.id))
            return {
                "access_token": res.session.access_token,
                "refresh_token": res.session.refresh_token,
                "expires_in": res.session.expires_in,
                "token_type": "bearer",
                "user": {"id": res.user.id, "email": res.user.email, "role": profile["role"]},
            }
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="Could not refresh session")
