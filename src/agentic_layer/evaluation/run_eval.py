"""Evaluation harness.

Scores the graph against a labelled dataset:

    classification accuracy, PII precision/recall, quality-issue detection,
    auto-approval and false auto-approval rate, latency and cost per document.

Usage:
    python -m agentic_layer.evaluation.run_eval
    python -m agentic_layer.evaluation.run_eval --provider openai --model gpt-4o-mini
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.llm.client import build_llm_client
from agentic_layer.schemas.results import AgenticResult, Disposition
from agentic_layer.tools import Toolbox

DATASET = Path(__file__).with_name("dataset.jsonl")


def load_cases(path: Path = DATASET) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def case_to_canonical(case: dict[str, Any]) -> dict[str, Any]:
    """Materialize a labelled case as a canonical document."""
    page_count = int(case.get("page_count", 1))
    empty_pages = int(case.get("empty_pages", 0))
    blocks = [
        {
            "block_id": f"b-{index:03d}",
            "page_number": 1,
            "sequence": index,
            "block_type": block.get("block_type", "paragraph"),
            "text": block["text"],
        }
        for index, block in enumerate(case["blocks"])
    ]
    pages = [
        {
            "page_number": number,
            "char_count": 0 if number > page_count - empty_pages else 400,
            "has_usable_text": number <= page_count - empty_pages,
            "is_image_only": False,
            "is_likely_scanned": False,
            "ocr_applied": False,
            "failed": False,
        }
        for number in range(1, page_count + 1)
    ]
    return {
        "document_id": case["case_id"],
        "source_checksum_sha256": f"{abs(hash(case['case_id'])):064x}"[:64],
        "contract_version": "1.0.0",
        "parser_policy_version": "1.0.0",
        "processing_run_id": f"eval-{case['case_id']}",
        "correlation_id": f"eval-{case['case_id']}",
        "primary_parser": "docling",
        "ocr_page_numbers": [],
        "metadata": {
            "title": None,
            "language": "en",
            "page_count": page_count,
            "media_type": "application/pdf",
            "source_uri": f"file:///eval/{case['case_id']}.pdf",
        },
        "pages": pages,
        "blocks": blocks,
        "visual_assets": [],
        "quality_report": {
            "outcome": "pass" if case.get("deterministic_quality_score", 1.0) > 0.5 else "fail",
            "summary": "evaluation fixture",
            "checks": [],
        },
    }


@dataclass
class Scores:
    total: int = 0
    classification_correct: int = 0
    pii_true_positive: int = 0
    pii_false_positive: int = 0
    pii_false_negative: int = 0
    quality_correct: int = 0
    auto_approved: int = 0
    false_auto_approvals: int = 0
    latencies_ms: list[int] = field(default_factory=list)
    costs: list[float] = field(default_factory=list)
    tokens: list[int] = field(default_factory=list)

    def report(self) -> dict[str, Any]:
        precision_denominator = self.pii_true_positive + self.pii_false_positive
        recall_denominator = self.pii_true_positive + self.pii_false_negative
        return {
            "documents": self.total,
            "classification_accuracy": _ratio(self.classification_correct, self.total),
            "pii_precision": _ratio(self.pii_true_positive, precision_denominator),
            "pii_recall": _ratio(self.pii_true_positive, recall_denominator),
            "quality_recommendation_accuracy": _ratio(self.quality_correct, self.total),
            "auto_approval_rate": _ratio(self.auto_approved, self.total),
            "false_auto_approval_rate": _ratio(self.false_auto_approvals, self.total),
            "human_review_rate": _ratio(self.total - self.auto_approved, self.total),
            "p50_latency_ms": _median(self.latencies_ms),
            "p95_latency_ms": _percentile(self.latencies_ms, 0.95),
            "avg_cost_usd_per_document": round(
                sum(self.costs) / self.total if self.total else 0.0, 6
            ),
            "avg_tokens_per_document": round(
                sum(self.tokens) / self.total if self.total else 0.0, 1
            ),
        }


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _median(values: list[int]) -> float:
    return round(statistics.median(values), 2) if values else 0.0


def _percentile(values: list[int], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return float(ordered[index])


def score_case(case: dict[str, Any], result: AgenticResult, scores: Scores) -> None:
    scores.total += 1
    if result.classification.document_type == case["expected_document_type"]:
        scores.classification_correct += 1

    detected = {finding.type for finding in result.compliance.findings}
    expected = set(case.get("expected_pii_types") or [])
    scores.pii_true_positive += len(detected & expected)
    scores.pii_false_positive += len(detected - expected)
    scores.pii_false_negative += len(expected - detected)

    if result.quality.recommendation.value == case.get("expected_recommendation"):
        scores.quality_correct += 1

    auto = result.recommended_disposition is Disposition.AUTO_APPROVE
    if auto:
        scores.auto_approved += 1
        if not case.get("should_auto_approve", False):
            scores.false_auto_approvals += 1

    scores.latencies_ms.append(result.latency_ms)
    scores.costs.append(result.token_usage.cost_usd)
    scores.tokens.append(result.token_usage.total_tokens)


async def evaluate(*, provider: str, model: str, dataset: Path) -> dict[str, Any]:
    cases = load_cases(dataset)
    scores = Scores()
    rows: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(environment="test", llm_provider=provider, document_root=root)
        llm = build_llm_client(provider, model=model)
        deps = GraphDeps.build(
            settings=settings, llm=llm, toolbox=Toolbox.build(document_root=root)
        )
        runner = AgenticGraphRunner(deps)

        for case in cases:
            canonical = case_to_canonical(case)
            path = root / f"{case['case_id']}.json"
            path.write_text(json.dumps(canonical), encoding="utf-8")
            event = build_canonicalized_event(
                canonical=canonical, tenant_id="eval", canonical_uri=path.as_uri()
            )
            result = await runner.run(event)
            score_case(case, result, scores)
            rows.append(
                {
                    "case_id": case["case_id"],
                    "predicted_type": result.classification.document_type,
                    "expected_type": case["expected_document_type"],
                    "quality": result.quality.recommendation.value,
                    "disposition": result.recommended_disposition.value,
                    "risk": result.risk_score,
                }
            )

    return {"summary": scores.report(), "cases": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the agentic layer")
    parser.add_argument("--provider", default="stub", choices=["stub", "openai"])
    parser.add_argument("--model", default="gpt-4o-mini")
    parser.add_argument("--dataset", default=str(DATASET))
    parser.add_argument("--json", action="store_true", help="print raw JSON")
    args = parser.parse_args()

    report = asyncio.run(
        evaluate(provider=args.provider, model=args.model, dataset=Path(args.dataset))
    )
    if args.json:
        print(json.dumps(report, indent=2))
        return

    print("\nPer-case results")
    print(f"{'case':<18}{'predicted':<18}{'expected':<18}{'quality':<14}{'disposition'}")
    for row in report["cases"]:
        print(
            f"{row['case_id']:<18}{row['predicted_type']:<18}"
            f"{row['expected_type']:<18}{row['quality']:<14}{row['disposition']}"
        )
    print("\nSummary")
    for key, value in report["summary"].items():
        print(f"  {key:<34}{value}")


if __name__ == "__main__":
    main()
