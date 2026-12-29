"""Search the caller's approved documents.

POST rather than GET, so that queries stay out of access logs.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agentic_layer.api.auth import CurrentReviewer
from agentic_layer.tools.search_tools import SearchHit

router = APIRouter(prefix="/api/search", tags=["search"])


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    limit: int = Field(default=5, ge=1, le=25)


@router.post("", response_model=list[SearchHit])
async def search(
    request: Request, reviewer: CurrentReviewer, payload: SearchRequest
) -> list[SearchHit]:
    """The tenant comes from the key, never from the request."""
    return await request.app.state.container.search_index.search(
        payload.query, payload.limit, tenant_id=reviewer.tenant_id
    )


__all__ = ["SearchRequest", "router"]
