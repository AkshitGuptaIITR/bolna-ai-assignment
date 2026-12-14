import asyncio
import logging

from fastapi import APIRouter, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import EngineDep
from app.schemas import HealthResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(engine: EngineDep, response: Response) -> HealthResponse:
    """Verify database connectivity with a bounded query."""
    try:
        async with asyncio.timeout(2), engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError):
        logger.warning("Database health check failed", exc_info=True)
        response.status_code = 503
        return HealthResponse(status="degraded", database="unavailable")

    return HealthResponse(status="ok", database="ok")
