"""Supabase client management and authentication dependencies.

Replaces the legacy mm_backend.supa implementation with robust error
handling and lazy initialization to avoid crashing on import when
environment variables are not yet loaded.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

try:
    import jwt as pyjwt
except ImportError:  # pragma: no cover
    pyjwt = None  # type: ignore[assignment]

from dotenv import find_dotenv, load_dotenv
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

try:
    from supabase import Client, create_client
except ImportError:
    Client = Any  # type: ignore

    def create_client(*args: Any, **kwargs: Any) -> Any:  # type: ignore[misc]
        raise RuntimeError("supabase package is not installed. Run `pip install supabase`.")


logger = logging.getLogger(__name__)

# Search for .env in current dir, parent dir, and sibling llm dir
backend_root = Path(__file__).resolve().parent.parent
project_root = backend_root.parent
for env_candidate in (
    backend_root / ".env",
    project_root / ".env",
    project_root / "llm" / ".env",
):
    if env_candidate.exists():
        load_dotenv(env_candidate)

load_dotenv(find_dotenv())

SUPABASE_URL = re.sub(r"/rest/v1/?$", "", (os.getenv("SUPABASE_URL") or "").strip()).rstrip("/")
SERVICE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_SERVICE_KEY")
ANON_KEY = os.getenv("SUPABASE_ANON_KEY")

_admin_client: Client | None = None


def is_supabase_configured() -> bool:
    """Check if valid Supabase connection settings are present in the environment."""
    return bool(SUPABASE_URL and (SERVICE_KEY or ANON_KEY))


def get_admin_client() -> Client:
    """Lazily initialize the Supabase Admin Client.

    Raises HTTPException or RuntimeError with a clear message if unconfigured.
    """
    global _admin_client
    if _admin_client is not None:
        return _admin_client

    if not SUPABASE_URL or not SERVICE_KEY:
        raise RuntimeError(
            "Supabase admin credentials missing. Please set SUPABASE_URL and "
            "SUPABASE_SERVICE_ROLE_KEY in your .env file."
        )

    _admin_client = create_client(SUPABASE_URL, SERVICE_KEY)
    return _admin_client


class _AdminProxy:
    """Proxy object allowing `admin.table(...)` attribute access with lazy initialization."""

    def __getattr__(self, name: str):
        return getattr(get_admin_client(), name)


# Exported admin client proxy (never logs users in; for backend storage/db operations only)
admin: Client = _AdminProxy()  # type: ignore[assignment]


def anon_client() -> Client:
    """Create a fresh anon-key client per auth call so sessions never leak between requests."""
    if not SUPABASE_URL or not ANON_KEY:
        raise HTTPException(
            status_code=500,
            detail=(
                "Supabase auth credentials missing.Please set SUPABASE_URL and SUPABASE_ANON_KEY in your .env file."
            ),
        )
    return create_client(SUPABASE_URL, ANON_KEY)


_REAL_ANON_CLIENT_FN = anon_client

_CACHE_MAX_SIZE = 2048
_PROFILE_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_PROFILE_CACHE_TTL = 30.0  # seconds

# Token cache entries: (id(anon_client), sha256(token)) -> (mono_expiry, unix_expiry | None, user)
_TOKEN_CACHE: dict[tuple[int, str], tuple[float, float | None, Any]] = {}
_TOKEN_CACHE_TTL = 30.0  # seconds
_JWKS_CLIENTS: dict[str, Any] = {}


def _evict_expired_or_oldest(cache: dict[Any, tuple[Any, ...]], max_size: int = _CACHE_MAX_SIZE) -> None:
    if len(cache) < max_size:
        return
    now = time.monotonic()
    expired = [k for k, v in cache.items() if now >= float(v[0])]
    for k in expired:
        cache.pop(k, None)
    if len(cache) >= max_size:
        # Remove oldest inserted entry
        oldest_key = next(iter(cache), None)
        if oldest_key is not None:
            cache.pop(oldest_key, None)


def clear_profile_cache(user_id: str | None = None) -> None:
    """Invalidate cached profile for a user or clear all."""
    if user_id:
        for key in [k for k in _PROFILE_CACHE if k[1] == user_id]:
            _PROFILE_CACHE.pop(key, None)
    else:
        _PROFILE_CACHE.clear()


def clear_token_cache(token: str | None = None, user_id: str | None = None) -> None:
    """Invalidate cached GoTrue user verification entries by raw token or user ID."""
    if token:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        for key in [k for k in _TOKEN_CACHE if k[1] == digest]:
            _TOKEN_CACHE.pop(key, None)
    elif user_id:
        uid_str = str(user_id)
        for key in [k for k, v in _TOKEN_CACHE.items() if str(getattr(v[2], "id", "")) == uid_str]:
            _TOKEN_CACHE.pop(key, None)
    else:
        _TOKEN_CACHE.clear()


def _unverified_jwt_exp(token: str) -> float | None:
    """Best-effort read of JWT `exp` claim for cache TTL clamping (never used for trust)."""
    if token.count(".") != 2:
        return None
    try:
        import base64

        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        exp = payload.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


_LOCAL_JWT_REJECTED = object()


def _try_local_jwt_verify(token: str) -> Any:
    """Verify JWT signature, audience, issuer, expiry, and role locally when keys are available.

    Returns a SimpleNamespace user on valid local verification, ``_LOCAL_JWT_REJECTED``
    if a locally verifiable token fails claim/expiry validation, or ``None`` if local
    verification is unavailable/unconfigured so GoTrue can inspect it.
    """
    if pyjwt is None or token.count(".") != 2 or anon_client is not _REAL_ANON_CLIENT_FN:
        return None
    try:
        header = pyjwt.get_unverified_header(token)
        alg = str(header.get("alg") or "")
        expected_aud = (os.getenv("SUPABASE_JWT_AUDIENCE") or "authenticated").strip()
        base_url = (SUPABASE_URL or os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
        expected_iss = f"{base_url}/auth/v1" if base_url else None

        decode_kwargs: dict[str, Any] = {
            "audience": expected_aud,
            "options": {"require": ["exp", "sub"], "verify_aud": True},
        }
        if expected_iss:
            decode_kwargs["issuer"] = expected_iss

        payload: dict[str, Any] | None = None
        jwt_secret = (os.getenv("SUPABASE_JWT_SECRET") or "").strip()
        if alg == "HS256" and jwt_secret:
            payload = pyjwt.decode(
                token,
                jwt_secret,
                algorithms=["HS256"],
                **decode_kwargs,
            )
        elif alg in ("RS256", "ES256") and base_url:
            jwks_url = f"{base_url}/auth/v1/.well-known/jwks.json"
            jwk_client = _JWKS_CLIENTS.get(jwks_url)
            if jwk_client is None:
                jwk_client = pyjwt.PyJWKClient(jwks_url, cache_keys=True, timeout=5)
                _JWKS_CLIENTS[jwks_url] = jwk_client
            signing_key = jwk_client.get_signing_key_from_jwt(token)
            payload = pyjwt.decode(
                token,
                signing_key.key,
                algorithms=[alg],
                **decode_kwargs,
            )
        else:
            return None

        if not payload or not payload.get("sub") or payload.get("role") != "authenticated":
            return _LOCAL_JWT_REJECTED

        return SimpleNamespace(
            id=str(payload["sub"]),
            email=payload.get("email"),
            app_metadata=payload.get("app_metadata") or {},
            user_metadata=payload.get("user_metadata") or {},
        )
    except (
        pyjwt.ExpiredSignatureError,
        pyjwt.InvalidAudienceError,
        pyjwt.InvalidIssuerError,
        pyjwt.MissingRequiredClaimError,
    ) as exc:
        logger.warning("Rejected token during local JWT claim validation: %s", type(exc).__name__)
        return _LOCAL_JWT_REJECTED
    except Exception:
        return None


def verify_access_token(token: str) -> Any:
    """Resolve authenticated Supabase user via local JWT verification or bounded GoTrue cache."""
    # 1. Fast stateless signature & claim check when asymmetric JWKS or SUPABASE_JWT_SECRET is available
    local_user = _try_local_jwt_verify(token)
    if local_user is _LOCAL_JWT_REJECTED:
        return None
    if local_user is not None:
        return local_user

    # 2. Short bounded token cache around GoTrue to prevent redundant HTTP hops on concurrent page requests
    now_mono = time.monotonic()
    now_wall = time.time()
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (id(anon_client), token_digest)

    cached = _TOKEN_CACHE.get(cache_key)
    if cached is not None:
        mono_exp, unix_exp, cached_user = cached
        if now_mono < mono_exp and (unix_exp is None or now_wall < unix_exp):
            return cached_user
        _TOKEN_CACHE.pop(cache_key, None)

    try:
        res = anon_client().auth.get_user(token)
        user = res.user if res else None
    except Exception as exc:
        logger.warning("Supabase token verification failed: %s", exc)
        user = None

    if user is not None:
        jwt_exp = _unverified_jwt_exp(token)
        ttl = _TOKEN_CACHE_TTL
        if jwt_exp is not None:
            remaining = jwt_exp - now_wall
            if remaining <= 0:
                return user
            ttl = min(ttl, remaining)
        _evict_expired_or_oldest(_TOKEN_CACHE)
        _TOKEN_CACHE[cache_key] = (now_mono + ttl, jwt_exp, user)

    return user


def require_active_profile(user_id: str) -> dict[str, Any]:
    """Return verified account metadata or reject the session."""
    now = time.monotonic()
    cache_key = (id(admin), user_id)
    cached = _PROFILE_CACHE.get(cache_key)
    if cached and now < cached[0]:
        cached_profile = cached[1]
        if cached_profile.get("suspended_at") is not None:
            raise HTTPException(403, "Account is suspended. Please contact support.")
        return cached_profile

    try:
        result = admin.table("profiles").select("role, suspended_at").eq("id", user_id).execute()
        profiles = result.data
    except Exception as exc:
        logger.warning("Account status lookup failed for user %s", user_id, exc_info=True)
        raise HTTPException(503, "Account status is temporarily unavailable.") from exc

    if profiles == []:
        raise HTTPException(403, "Account profile is unavailable.")
    if not isinstance(profiles, list) or len(profiles) != 1:
        raise HTTPException(503, "Account status is temporarily unavailable.")
    raw_profile = profiles[0]
    if (
        not isinstance(raw_profile, dict)
        or "suspended_at" not in raw_profile
        or not isinstance(raw_profile.get("role"), str)
    ):
        raise HTTPException(503, "Account status is temporarily unavailable.")
    profile: dict[str, Any] = dict(raw_profile)
    if profile["suspended_at"] is not None:
        raise HTTPException(403, "Account is suspended. Please contact support.")

    _evict_expired_or_oldest(_PROFILE_CACHE)
    _PROFILE_CACHE[cache_key] = (now + _PROFILE_CACHE_TTL, profile)
    return profile


bearer = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),  # noqa: B008
):
    """Validate token from Authorization header OR HttpOnly cookie via Supabase auth."""
    token: str | None = None
    if creds and hasattr(creds, "credentials") and creds.credentials:
        token = creds.credentials
    elif request.cookies.get("access_token"):
        token = request.cookies.get("access_token")
    elif request.headers.get("Authorization"):
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()

    if not token:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not is_supabase_configured():
        raise HTTPException(
            status_code=500,
            detail="Supabase authentication is not configured on this server.",
        )

    user = verify_access_token(token)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.profile = require_active_profile(str(user.id))

    # Store user in request state for downstream rate limiting and logging
    request.state.user = user

    return user


def current_user_id(user=Depends(get_current_user)) -> UUID:  # noqa: B008
    """Extract and validate the UUID of the authenticated user."""
    return UUID(user.id)
