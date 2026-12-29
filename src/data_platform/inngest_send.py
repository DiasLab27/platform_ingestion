"""Send document.canonicalized to the local Inngest dev server.

`platform-run` does **not** talk to Inngest (it uses LocalStepRunner). To see a
run in http://localhost:8288 you must:

1. uvicorn agentic_layer.api.server:app --port 8000
2. npx inngest-cli@latest dev -u http://localhost:8000/api/inngest
3. platform-inngest-send          # this command

Or paste the JSON this command prints into Inngest → Send event.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.events.keys import make_run_id
from agentic_layer.events.names import EventName
from agentic_layer.production import UnsafeSettingsError, handoff_problems, require_safe
from agentic_layer.tools.document_store import read_canonical
from pdf_ingestion.adapters.storage import ArtifactRoot, FsspecCanonicalDocumentStore
from pdf_ingestion.adapters.storage.artifact_root import (
    location_uri,
    resolve_location,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = ROOT / "output"
DEFAULT_DOCUMENT_ID = "sample-report"


def _default_canonical() -> str:
    """The latest version of the sample that `platform-run` ingests by default."""
    root = ArtifactRoot(DEFAULT_OUTPUT)
    location = FsspecCanonicalDocumentStore(root).latest_location(DEFAULT_DOCUMENT_ID)
    if location is None:
        raise SystemExit(
            f"No canonical document for {DEFAULT_DOCUMENT_ID!r} in {DEFAULT_OUTPUT}.\n"
            "Run `platform-run` once first, or pass --canonical <path or URI>."
        )
    return location


def _load_canonical(location: str, settings: Settings) -> dict:
    try:
        return read_canonical(
            location, root=settings.document_root, storage_options=settings.storage_options
        )
    except FileNotFoundError as exc:
        raise SystemExit(
            f"{exc}\nRun `platform-run` once first, or pass --canonical <path or URI>."
        ) from exc
    except ValueError as exc:
        raise SystemExit(f"{exc}\nCheck AGENTIC_DOCUMENT_ROOT.") from exc


def build_inngest_payload(*, canonical: dict, location: str, tenant: str, fresh: bool) -> dict:
    event = build_canonicalized_event(
        canonical=canonical,
        tenant_id=tenant,
        canonical_uri=location_uri(location),
        source_uri=str(canonical.get("source_uri") or location),
    )
    if fresh:
        suffix = f":{int(time.time())}:{uuid.uuid4().hex[:8]}"
        # Prefix so make_run_id (first 24 hex chars) also changes.
        new_key = hashlib.sha256(f"{event.idempotency_key}{suffix}".encode()).hexdigest()
        event = event.model_copy(
            update={"idempotency_key": new_key, "run_id": make_run_id(idempotency_key=new_key)}
        )
    return {
        "id": str(uuid.uuid4()),
        "name": EventName.DOCUMENT_CANONICALIZED.value,
        "data": event.model_dump(mode="json"),
        "ts": int(time.time() * 1000),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Invoke agentic-pipeline in the Inngest UI for an ingested document"
    )
    parser.add_argument("--canonical", help="path or URI of the canonical JSON")
    parser.add_argument("--tenant", default="acme")
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="new idempotency key so Inngest runs again instead of skipping a duplicate",
    )
    parser.add_argument(
        "--print-only",
        action="store_true",
        help="print the event JSON for the Inngest Send Event form; do not POST",
    )
    parser.add_argument(
        "--inngest-url",
        help="override Inngest base URL (default AGENTIC_INNGEST_BASE_URL)",
    )
    args = parser.parse_args(argv)

    settings = Settings()
    if args.inngest_url:
        settings.inngest_base_url = args.inngest_url
    if not args.print_only:
        try:
            require_safe(settings, handoff_problems(settings))
        except UnsafeSettingsError as exc:
            raise SystemExit(str(exc)) from exc
    location = resolve_location(args.canonical or _default_canonical())
    payload = build_inngest_payload(
        canonical=_load_canonical(location, settings),
        location=location,
        tenant=args.tenant,
        fresh=args.fresh,
    )
    base = settings.inngest_base_url.rstrip("/")

    print("Event name :", payload["name"])
    print("document_id:", payload["data"]["document_id"])
    print("run_id     :", payload["data"]["run_id"])
    print("pages      :", payload["data"]["page_count"])
    print()
    if args.print_only:
        print("Paste this into Inngest → Send event (name + data):")
        print(json.dumps({"name": payload["name"], "data": payload["data"]}, indent=2))
        return 0

    print(f"Sending to {base}")
    try:
        # The event key is part of the URL, so neither may be printed.
        response = httpx.post(
            f"{base}/e/{settings.inngest_event_key or 'dev'}", json=payload, timeout=15.0
        )
    except httpx.HTTPError as exc:
        raise SystemExit(
            f"Could not reach Inngest at {base}: {type(exc).__name__}\n"
            "Start it first:\n"
            "  uvicorn agentic_layer.api.server:app --port 8000\n"
            "  npx inngest-cli@latest dev -u http://localhost:8000/api/inngest\n"
            "Then open http://localhost:8288"
        ) from None
    if not response.is_success:
        raise SystemExit(f"Inngest at {base} refused the event: HTTP {response.status_code}")

    print("Inngest accepted the event.")
    print("Open http://localhost:8288 → Runs → agentic-pipeline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
