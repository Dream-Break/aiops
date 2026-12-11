from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.redis import check_redis_health

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)) -> dict:
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    redis_ok = await check_redis_health()

    return {
        "status": "ok" if (db_ok and redis_ok) else "degraded",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "sprint": "V2.0-B",
        "demo_mode": bool(settings.ENABLE_DEMO_SEED),
        "components": {
            "database": "ok" if db_ok else "error",
            "redis": "ok" if redis_ok else "error",
        },
    }
