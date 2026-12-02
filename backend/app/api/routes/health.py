
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.database.session import get_db
from backend.app.services.ai.provider import get_provider_model
from backend.app.services.ai.usage_manager import get_local_quota_availability


router = APIRouter()


def _ai_status(db: Session, *, database_available: bool) -> dict[str, str | bool]:
    configured = settings.is_ai_configured()
    local_quota = (
        get_local_quota_availability(
            db,
            settings.AI_PROVIDER,
            get_provider_model(settings.AI_PROVIDER),
        )
        if database_available
        else "unknown"
    )
    return {
        "configuration": "configured" if configured else "unconfigured",
        "local_quota": local_quota,
        "brain_available": configured and local_quota == "available",
        "provider": settings.AI_PROVIDER,
        "provider_reachability": "unknown",
    }


@router.get("/database")
def database_health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database health check is temporarily unavailable.",
        ) from None

    return {
        "status": "healthy",
        "database": "connected",
    }


@router.get("/ready")
def readiness_check(db: Session = Depends(get_db)):
    """Report current database readiness without making AI provider calls."""
    try:
        db.execute(text("SELECT 1"))
        ai_status = _ai_status(db, database_available=True)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "not_ready",
                "application": "live",
                "database": "unavailable",
                "ai": _ai_status(db, database_available=False),
            },
        )

    return {
        "status": "ready",
        "application": "live",
        "database": "ready",
        "ai": ai_status,
    }
