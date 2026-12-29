"""Bearer-key authentication for the review API.

A key identifies exactly one reviewer in one tenant. Only SHA-256 digests are
configured on the server; that is sufficient because keys are generated with
256 bits of entropy, never chosen by a person.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from agentic_layer.config import ReviewApiKey

_bearer = HTTPBearer(auto_error=False, description="Reviewer API key")


@dataclass(frozen=True, slots=True)
class Reviewer:
    reviewer_id: str
    tenant_id: str


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def generate_key() -> str:
    return f"rvw_{secrets.token_urlsafe(32)}"


def find_key(key: str, configured: list[ReviewApiKey]) -> ReviewApiKey | None:
    digest = hash_key(key)
    for entry in configured:
        if hmac.compare_digest(digest, entry.key_sha256):
            return entry
    return None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"}
    )


async def require_reviewer(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Reviewer:
    """Resolve the caller and count the request against their limit.

    With no keys configured, every request is refused.
    """
    container = getattr(request.app.state, "container", None)
    if container is None:  # pragma: no cover - misconfiguration guard
        raise HTTPException(status_code=503, detail="Application container not ready")
    entry = (
        find_key(credentials.credentials, container.settings.review_api_keys)
        if credentials
        else None
    )
    if entry is None:
        raise _unauthorized("Missing or invalid API key")
    if entry.expires_at is not None and entry.expires_at <= datetime.now(UTC):
        raise _unauthorized("This API key has expired")

    reviewer = Reviewer(reviewer_id=entry.reviewer_id, tenant_id=entry.tenant_id)
    wait_seconds = container.rate_limiter.retry_after(reviewer)
    if wait_seconds is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many requests",
            headers={"Retry-After": str(wait_seconds)},
        )
    return reviewer


CurrentReviewer = Annotated[Reviewer, Depends(require_reviewer)]

__all__ = [
    "CurrentReviewer",
    "Reviewer",
    "find_key",
    "generate_key",
    "hash_key",
    "require_reviewer",
]
