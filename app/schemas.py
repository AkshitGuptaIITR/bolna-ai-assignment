from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Response payload for the health check endpoint."""

    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable"]
