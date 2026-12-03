import asyncio
import logging
from uuid import UUID

from core.supabase import admin, get_current_user
from fastapi import APIRouter, Depends, Request

logger = logging.getLogger(__name__)

router = APIRouter(tags=["User"])


@router.get("/me", status_code=200)
async def me(request: Request, user=Depends(get_current_user)):
    profile: dict[str, object] | None = None
    pool = getattr(request.app.state, "pool", None)
    if pool is not None:
        try:
            row = await pool.fetchrow("SELECT * FROM public.profiles WHERE id = $1", UUID(str(user.id)))
            if row:
                profile = dict(row)
        except Exception as exc:
            logger.warning("Could not fetch user profile via pool for %s: %s", user.id, exc)

    if profile is None:
        try:
            res = await asyncio.to_thread(lambda: admin.table("profiles").select("*").eq("id", user.id).execute())
            if res and isinstance(res.data, list) and res.data and isinstance(res.data[0], dict):
                profile = dict(res.data[0])
        except Exception as exc:
            logger.warning("Could not fetch user profile for %s: %s", user.id, exc)

    return {
        "id": user.id,
        "email": user.email,
        "profile": profile,
    }
