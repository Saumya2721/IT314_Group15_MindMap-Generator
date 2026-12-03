"""Authentication routes. Business logic and schemas are isolated in auth/."""

from urllib.parse import urlencode, urlparse

from auth.schemas import (
    ForgotPasswordRequest,
    GoogleCallbackRequest,
    RefreshTokenRequest,
    ResetPasswordRequest,
    SignupRequest,
    UserCredentials,
)
from auth.service import AuthService
from core.config import settings
from core.security import clear_auth_cookies, set_auth_cookies
from core.supabase import clear_token_cache, get_current_user
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/signup", status_code=200)
def signup(user: SignupRequest, response: Response):
    result = AuthService.signup(email=user.email, password=user.password, name=user.name)
    return result


@router.post("/login", status_code=200)
def login(user: UserCredentials, response: Response):
    session_data = AuthService.login(email=user.email, password=user.password)
    # Set standard HttpOnly cookies for secure session management
    set_auth_cookies(
        response=response,
        access_token=session_data["access_token"],
        refresh_token=session_data.get("refresh_token"),
        expires_in=session_data.get("expires_in", 3600),
    )
    return session_data


@router.get("/google", status_code=200)
def google_login(
    response: Response,
    redirect_to: str | None = Query(None, description="Custom redirect URL after Google sign-in"),
):
    auth_data = AuthService.get_google_auth_url(redirect_to=redirect_to)
    if auth_data.get("code_verifier"):
        response.set_cookie(
            key="oauth_code_verifier",
            value=auth_data["code_verifier"],
            httponly=True,
            secure=settings.COOKIE_SECURE,
            samesite="lax",
            max_age=600,
        )
    return auth_data


@router.get("/callback", status_code=307)
def google_callback_get(
    code: str | None = Query(None),
    error: str | None = Query(None),
    error_description: str | None = Query(None),
):
    """Fallback redirect to frontend callback page if Google OAuth lands on backend directly."""
    query_params: dict[str, str] = {}
    if code:
        query_params["code"] = code
    if error:
        query_params["error"] = error
    if error_description:
        query_params["error_description"] = error_description

    query = f"?{urlencode(query_params)}" if query_params else ""
    target_url = f"{settings.FRONTEND_URL}/auth/callback{query}"

    # Validate target URL to satisfy CodeQL py/url-redirection check and prevent open redirection
    target_clean = target_url.replace("\\", "/")
    parsed = urlparse(target_clean)
    allowed_hosts = {
        urlparse(settings.FRONTEND_URL).netloc,
        "localhost:3000",
        "127.0.0.1:3000",
        "localhost:5173",
        "127.0.0.1:5173",
    }
    if parsed.netloc in allowed_hosts and parsed.scheme in ("http", "https"):
        return RedirectResponse(url=target_url)
    return RedirectResponse(url=f"{settings.FRONTEND_URL}/auth/callback")


@router.post("/google/callback", status_code=200)
def google_callback(body: GoogleCallbackRequest, request: Request, response: Response):
    code_verifier = body.code_verifier or request.cookies.get("oauth_code_verifier")
    session_data = AuthService.exchange_code_for_session(code=body.code, code_verifier=code_verifier)
    response.delete_cookie(key="oauth_code_verifier")
    # Set standard HttpOnly cookies upon successful Google OAuth callback
    set_auth_cookies(
        response=response,
        access_token=session_data["access_token"],
        refresh_token=session_data.get("refresh_token"),
        expires_in=session_data.get("expires_in", 3600),
    )
    return session_data


@router.post("/forgot-password", status_code=200)
def forgot_password(body: ForgotPasswordRequest):
    return AuthService.forgot_password(email=body.email, redirect_to=body.redirect_to)


@router.post("/reset-password", status_code=200)
def reset_password(
    body: ResetPasswordRequest,
    request: Request,
    current_user=Depends(get_current_user),
):
    token = None
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1]
    elif request.cookies.get("access_token"):
        token = request.cookies.get("access_token")

    if not token:
        raise HTTPException(status_code=401, detail="Authentication required to reset password")

    res = AuthService.reset_password(token=token, new_password=body.new_password)
    clear_token_cache(token=token)
    return res


@router.post("/refresh", status_code=200)
def refresh_token(request: Request, response: Response, body: RefreshTokenRequest | None = None):
    token = None
    if body and body.refresh_token:
        token = body.refresh_token
    elif request.cookies.get("refresh_token"):
        token = request.cookies.get("refresh_token")

    if not token:
        raise HTTPException(status_code=401, detail="Refresh token required")

    session_data = AuthService.refresh_session(token)
    set_auth_cookies(
        response=response,
        access_token=session_data["access_token"],
        refresh_token=session_data.get("refresh_token"),
        expires_in=session_data.get("expires_in", 3600),
    )
    return session_data


@router.post("/logout", status_code=200)
def logout(request: Request, response: Response):
    token = request.cookies.get("access_token")
    auth_header = request.headers.get("Authorization")
    if not token and auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1]
    if token:
        clear_token_cache(token=token)
    clear_auth_cookies(response)
    return {"message": "Logged out successfully"}
