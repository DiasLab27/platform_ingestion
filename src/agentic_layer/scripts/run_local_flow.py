"""End-to-end local demo — no Docker, no Inngest server, no API keys.

Runs the real code path (Dagster handoff -> workflow -> LangGraph -> persistence
-> approval -> downstream) with the local step runner against your local
PostgreSQL, and prints what each stage decided.

Usage:
    python -m agentic_layer.scripts.run_local_flow
    python -m agentic_layer.scripts.run_local_flow --canonical output/canonical/<id>.json
    python -m agentic_layer.scripts.run_local_flow --review-decision APPROVED_WITH_EDITS
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.persistence.migrate import SchemaError
from agentic_layer.production import refuse_demo_in_production
from agentic_layer.schemas.review import ReviewDecision
from agentic_layer.workflow.container import build_container
from agentic_layer.workflow.steps import LocalStepRunner

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")

SAMPLE = Path(__file__).resolve().parents[3] / "examples" / "sample_canonical.json"


def _print_header(title: str) -> None:
    print(f"\n{'=' * 68}\n{title}\n{'=' * 68}")


def _resolve_canonical(argument: str | None) -> Path:
    if argument:
        path = Path(argument).expanduser().resolve()
        if not path.exists():
            raise SystemExit(f"Canonical document not found: {path}")
        return path
    if SAMPLE.exists():
        return SAMPLE
    raise SystemExit("No canonical document supplied and the bundled sample is missing.")


async def _run(args: argparse.Namespace) -> int:
    canonical_path = _resolve_canonical(args.canonical)
    canonical: dict[str, Any] = json.loads(canonical_path.read_text(encoding="utf-8"))

    transport = InMemoryEventPublisher()
    overrides: dict[str, Any] = {
        "environment": "local",
        "document_root": canonical_path.parent,
    }
    if args.database_url:
        overrides["database_url"] = args.database_url
    if args.llm_provider:
        overrides["llm_provider"] = args.llm_provider
    settings = Settings(**overrides)

    _print_header("0. Environment")
    print(f"canonical     : {canonical_path}")
    print(f"database      : {_mask(settings.database_url)}")
    print(f"llm provider  : {settings.llm_provider}")

    _print_header("1. Dagster handoff: document.canonicalized")
    event = build_canonicalized_event(
        canonical=canonical,
        tenant_id=args.tenant,
        canonical_uri=canonical_path.as_uri(),
    )
    print(f"document_id   : {event.document_id}")
    print(f"run_id        : {event.run_id}")
    print(f"idempotency   : {event.idempotency_key[:24]}...")
    print(f"pages         : {event.page_count}")
    print(f"deterministic quality: {event.deterministic_quality_score}")

    async with build_container(settings=settings, transport=transport) as container:
        # Publishing through the database-backed outbox: the second call is a no-op.
        first = await container.publisher.publish(
            event, idempotency_key=event.idempotency_key
        )
        second = await container.publisher.publish(
            event, idempotency_key=event.idempotency_key
        )
        print(f"emitted       : {first} (duplicate suppressed: {not second})")

        # Pre-seed the reviewer decision so the wait resolves immediately.
        review_id_hint = f"document.review.completed:{_review_id(event.run_id)}"
        inbox = {}
        if args.review_decision:
            inbox[review_id_hint] = {
                "decision": args.review_decision,
                "reviewer_id": args.reviewer_id,
                "human_edits": json.loads(args.human_edits) if args.human_edits else {},
                "notes": "local demo decision",
            }
        step = LocalStepRunner(publisher=transport, inbox=inbox)

        _print_header("2-4. Inngest workflow + LangGraph reasoning + persistence")
        outcome = await container.workflow.execute(event, step)
        for name in step.executed_steps:
            print(f"  step: {name}")

        result = await container.results.latest_for_run(event.run_id)
        if result is not None:
            payload = result.result
            print("\nLangGraph result")
            print(f"  document_type : {payload['classification']['document_type']} "
                  f"(confidence {payload['classification']['confidence']})")
            print(f"  title         : {payload['metadata']['title']}")
            print(f"  quality       : {payload['quality']['score']} "
                  f"-> {payload['quality']['recommendation']}")
            print(f"  compliance    : {payload['compliance']['disposition']} "
                  f"(risk {payload['compliance']['risk_score']}, "
                  f"{len(payload['compliance']['findings'])} findings)")
            print(f"  topics        : {payload['enrichment']['topics'][:6]}")
            print(f"  tokens        : {payload['token_usage']['total_tokens']} "
                  f"across {payload['token_usage']['llm_calls']} calls")

        _print_header("5-8. Review policy, approval and events")
        print(f"status        : {outcome.status}")
        print(f"disposition   : {outcome.disposition}")
        print(f"risk_score    : {outcome.risk_score}")
        print(f"review_id     : {outcome.review_id}")
        print(f"intelligence  : {outcome.intelligence_id}")
        if outcome.review_reasons:
            print("review reasons:")
            for reason in outcome.review_reasons:
                print(f"  - {reason}")
        print("\nevents emitted:")
        for name in transport.names():
            print(f"  - {name}")

        approved = [e for e in transport.of("document.approved")]
        if approved:
            _print_header("9-10. Downstream consumers (independent, idempotent)")
            event_approved = approved[0]
            for consumer in (
                container.vector_indexer,
                container.catalog_sync,
                container.delta_writer,
                container.notifier,
            ):
                response = await consumer.handle(event_approved)  # type: ignore[arg-type]
                print(f"  {consumer.name:<16} {response}")

        _print_header("Audit log (tool calls)")
        counts: dict[str, int] = {}
        for record in container.graph_deps.toolbox.audit_log.records:
            counts[record.tool] = counts.get(record.tool, 0) + 1
        for tool, count in sorted(counts.items()):
            print(f"  {tool:<24} {count}")

    return 0


def _mask(url: str) -> str:
    """Hide the password when echoing a connection URL to the console."""
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


def _review_id(run_id: str) -> str:
    from agentic_layer.events.keys import make_review_id

    return make_review_id(run_id=run_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the agentic layer end to end locally")
    parser.add_argument("--canonical", help="path to a canonical document JSON file")
    parser.add_argument("--tenant", default="demo-tenant")
    parser.add_argument(
        "--database-url",
        help="SQLAlchemy async URL; defaults to AGENTIC_DATABASE_URL / .env",
    )
    parser.add_argument(
        "--llm-provider",
        choices=["stub", "openai"],
        help="override the model provider for this run",
    )
    parser.add_argument(
        "--review-decision",
        choices=[decision.value for decision in ReviewDecision],
        default="APPROVED",
        help="reviewer decision to simulate if the policy requires review",
    )
    parser.add_argument("--reviewer-id", default="demo.reviewer")
    parser.add_argument("--human-edits", help="JSON object of reviewer edits")
    args = parser.parse_args()
    refuse_demo_in_production("agentic-demo")
    try:
        raise SystemExit(asyncio.run(_run(args)))
    except SchemaError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
