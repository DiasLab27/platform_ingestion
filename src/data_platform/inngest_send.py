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

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CANONICAL = ROOT / "output" / "canonical" / "sample-report.v1.canonical.json"


def _resolve_canonical(argument: str | None) -> Path:
    path = Path(argument).expanduser().resolve() if argument else DEFAULT_CANONICAL
    if not path.exists():
        raise SystemExit(
            f"Canonical JSON not found: {path}\n"
            "Run `platform-run` once first, or pass --canonical <file>."
        )
    return path


def build_inngest_payload(*, canonical_path: Path, tenant: str, fresh: bool) -> dict:
    canonical = json.loads(canonical_path.read_text(encoding="utf-8"))
    event = build_canonicalized_event(
        canonical=canonical,
        tenant_id=tenant,
        canonical_uri=canonical_path.as_uri(),
        source_uri=str(canonical.get("source_uri") or canonical_path),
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
    parser.add_argument("--canonical", help="canonical JSON path")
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

    canonical_path = _resolve_canonical(args.canonical)
    payload = build_inngest_payload(
        canonical_path=canonical_path, tenant=args.tenant, fresh=args.fresh
    )
    settings = Settings()
    base = (args.inngest_url or settings.inngest_base_url).rstrip("/")
    event_key = settings.inngest_event_key or "dev"
    url = f"{base}/e/{event_key}"

    print("Event name :", payload["name"])
    print("document_id:", payload["data"]["document_id"])
    print("run_id     :", payload["data"]["run_id"])
    print("pages      :", payload["data"]["page_count"])
    print()
    if args.print_only:
        print("Paste this into Inngest → Send event (name + data):")
        print(json.dumps({"name": payload["name"], "data": payload["data"]}, indent=2))
        return 0

    print(f"POST {url}")
    try:
        response = httpx.post(url, json=payload, timeout=15.0)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise SystemExit(
            f"Could not reach Inngest at {url}: {exc}\n"
            "Start it first:\n"
            "  uvicorn agentic_layer.api.server:app --port 8000\n"
            "  npx inngest-cli@latest dev -u http://localhost:8000/api/inngest\n"
            "Then open http://localhost:8288"
        ) from exc

    print("Inngest accepted the event.")
    print("Open http://localhost:8288 → Runs → agentic-pipeline")
    return 0


if __name__ == "__main__":
    sys.exit(main())
