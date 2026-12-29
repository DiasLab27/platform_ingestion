"""Checks that stop production services from starting with development settings.

Active only with AGENTIC_ENVIRONMENT=production. Every problem is reported at once,
naming the setting but never its value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import make_url

from agentic_layer.config import Settings

MIN_PASSWORD_LENGTH = 12
MIN_SIGNING_KEY_LENGTH = 32


class UnsafeSettingsError(RuntimeError):
    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        lines = "".join(f"\n  - {problem}" for problem in problems)
        super().__init__(f"Refusing to start in production:{lines}")


def handoff_problems(settings: Settings) -> list[str]:
    """Settings needed by every process that records and sends events."""
    problems = _password_problems("AGENTIC_DATABASE_URL", _url_login(settings.database_url))
    if not settings.inngest_base_url.startswith("https://"):
        problems.append(
            "AGENTIC_INNGEST_BASE_URL must be an https:// URL (Inngest Cloud: https://inn.gs)"
        )
    if not settings.inngest_event_key:
        problems.append("AGENTIC_INNGEST_EVENT_KEY is not set")
    return problems


def service_problems(settings: Settings, environ: Mapping[str, str] = os.environ) -> list[str]:
    """Settings needed by the API process, which also runs the workflow and the model."""
    problems = handoff_problems(settings)

    checkpoints = settings.checkpoint_database_url.strip()
    if checkpoints:
        problems += _password_problems(
            "AGENTIC_CHECKPOINT_DATABASE_URL", _conninfo_login(checkpoints)
        )
    else:
        problems.append(
            "AGENTIC_CHECKPOINT_DATABASE_URL is empty: checkpoints would be lost on restart"
        )

    if settings.inngest_dev:
        problems.append("AGENTIC_INNGEST_DEV must be false: dev mode accepts unsigned requests")
    if environ.get("INNGEST_DEV", "").lower() not in {"", "0", "false"}:
        problems.append("INNGEST_DEV must not be set: it redirects the Inngest SDK")
    if len(settings.inngest_signing_key) < MIN_SIGNING_KEY_LENGTH:
        problems.append("AGENTIC_INNGEST_SIGNING_KEY is not set or too short")

    if settings.llm_provider == "stub":
        problems.append("AGENTIC_LLM_PROVIDER is stub: it returns dummy answers")
    uses_openai = "openai" in (settings.llm_provider, settings.embedding_provider)
    if uses_openai and not environ.get("OPENAI_API_KEY"):
        problems.append("OPENAI_API_KEY is not set")

    if "://" not in settings.document_root and not Path(settings.document_root).is_absolute():
        problems.append("AGENTIC_DOCUMENT_ROOT must be an absolute path or a storage URI")

    if not settings.review_api_keys:
        problems.append("AGENTIC_REVIEW_API_KEYS is empty: nobody could review documents")
    problems += [
        f"AGENTIC_REVIEW_API_KEYS: the key of {key.reviewer_id!r} has no expires_at"
        for key in settings.review_api_keys
        if key.expires_at is None
    ]
    return problems


def require_safe(settings: Settings, problems: list[str]) -> None:
    if settings.environment == "production" and problems:
        raise UnsafeSettingsError(problems)


def refuse_demo_in_production(command: str) -> None:
    """Demo commands decide reviews themselves, so they must not touch production data."""
    if Settings().environment == "production":
        raise SystemExit(
            f"{command} is a local demo that simulates the reviewer. "
            "It does not run with AGENTIC_ENVIRONMENT=production."
        )


def _url_login(url: str) -> tuple[str | None, str | None] | None:
    try:
        parsed = make_url(url)
        password = parsed.password or parsed.query.get("password")
        return parsed.username, str(password) if password else None
    except Exception:  # noqa: BLE001 - the original message may contain the password
        return None


def _conninfo_login(conninfo: str) -> tuple[str | None, str | None] | None:
    try:
        parsed = conninfo_to_dict(conninfo)
    except Exception:  # noqa: BLE001 - the original message may contain the password
        return None
    user, password = parsed.get("user"), parsed.get("password")
    return (str(user) if user else None, str(password) if password else None)


def _password_problems(name: str, login: tuple[str | None, str | None] | None) -> list[str]:
    if login is None:
        return [f"{name} is not a valid database URL"]
    user, password = login
    # No password at all is allowed: the server may use certificates or a password file.
    if password is not None and (len(password) < MIN_PASSWORD_LENGTH or password == user):
        return [
            f"{name} has a default or weak password (use {MIN_PASSWORD_LENGTH}+ characters)"
        ]
    return []


__all__ = [
    "UnsafeSettingsError",
    "handoff_problems",
    "refuse_demo_in_production",
    "require_safe",
    "service_problems",
]
