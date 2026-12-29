"""Deterministic PII / secret scanners.

These run before any LLM reasoning: regex and heuristic NER produce candidate
findings, the model adds context, and deterministic policy decides disposition.
Raw matches are never returned in full — only redacted samples.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.schemas.results import ComplianceFinding, Severity
from agentic_layer.tools.base import Tool, ToolContext

_PATTERNS: list[tuple[str, re.Pattern[str], Severity, str]] = [
    ("email", re.compile(r"\b[\w.%-]+@[\w.-]+\.[A-Za-z]{2,}\b"), Severity.MEDIUM, "redact"),
    ("phone", re.compile(r"\b(?:\+\d{1,3}[ -]?)?(?:\(\d{3}\)|\d{3})[ -]?\d{3}[ -]?\d{4}\b"),
     Severity.MEDIUM, "redact"),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), Severity.CRITICAL, "quarantine"),
    ("credit_card", re.compile(r"\b(?:\d[ -]*?){13,16}\b"), Severity.HIGH, "redact"),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"), Severity.HIGH, "review"),
    ("ip_address", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), Severity.LOW, "allow"),
    ("date_of_birth", re.compile(r"\b(?:DOB|date of birth)\b[:\s]*\S+", re.IGNORECASE),
     Severity.HIGH, "review"),
]

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str], Severity]] = [
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), Severity.CRITICAL),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), Severity.CRITICAL),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"), Severity.CRITICAL),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}\b"), Severity.HIGH),
    ("password_assignment", re.compile(r"\bpassword\s*[:=]\s*\S{6,}", re.IGNORECASE),
     Severity.HIGH),
]

# Detection only needs the header of a private key; masking must cover its body.
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)

_PERSON_HINT = re.compile(
    r"\b(?:Mr\.|Mrs\.|Ms\.|Dr\.)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?"
    r"|\b[A-Z][a-z]+\s+[A-Z][a-z]+(?=,\s*(?:CEO|CFO|Director|Manager|Employee))"
)


def redact(value: str) -> str:
    """Keep only enough of a match to make a finding actionable."""
    stripped = value.strip()
    if len(stripped) <= 4:
        return "*" * len(stripped)
    return f"{stripped[:2]}{'*' * max(3, len(stripped) - 4)}{stripped[-2:]}"[:120]


def _passes_luhn(number: str) -> bool:
    digits = [int(char) for char in reversed(number) if char.isdigit()]
    doubled = (sum(divmod(2 * digit, 10)) for digit in digits[1::2])
    return (sum(digits[::2]) + sum(doubled)) % 10 == 0


def mask_sensitive(text: str) -> str:
    """Replace PII and secrets with their type, e.g. `[email]`.

    Unlike the reviewed findings this is final, so kinds the policy allows and
    guessed person names stay, and card numbers need a valid check digit: rows of
    figures look like card numbers otherwise.
    """
    text = _PRIVATE_KEY_BLOCK.sub("[private_key]", text)
    for kind, pattern, _ in _SECRET_PATTERNS:
        text = pattern.sub(f"[{kind}]", text)
    for kind, pattern, _, action in _PATTERNS:
        if action == "allow":
            continue
        if kind == "credit_card":
            text = pattern.sub(
                lambda match: "[credit_card]" if _passes_luhn(match[0]) else match[0], text
            )
        else:
            text = pattern.sub(f"[{kind}]", text)
    return text


def scan_text(text: str, *, location: str = "document") -> list[ComplianceFinding]:
    """Regex + heuristic NER pass over one chunk of text."""
    findings: list[ComplianceFinding] = []
    for kind, pattern, severity, action in _PATTERNS:
        for match in pattern.finditer(text):
            findings.append(
                ComplianceFinding(
                    type=kind,
                    severity=severity,
                    confidence=0.9,
                    location=location,
                    recommended_action=action,
                    detector="regex",
                    redacted_sample=redact(match.group(0)),
                )
            )
    for kind, pattern, severity in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            findings.append(
                ComplianceFinding(
                    type=kind,
                    severity=severity,
                    confidence=0.95,
                    location=location,
                    recommended_action="quarantine",
                    detector="secret",
                    redacted_sample=redact(match.group(0)),
                )
            )
    for match in _PERSON_HINT.finditer(text):
        findings.append(
            ComplianceFinding(
                type="person_name",
                severity=Severity.LOW,
                confidence=0.55,
                location=location,
                recommended_action="review",
                detector="ner",
                redacted_sample=redact(match.group(0)),
            )
        )
    return _deduplicate(findings)


def _deduplicate(findings: Iterable[ComplianceFinding]) -> list[ComplianceFinding]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[ComplianceFinding] = []
    for finding in findings:
        key = (finding.type, finding.redacted_sample, finding.location)
        if key in seen:
            continue
        seen.add(key)
        unique.append(finding)
    return unique


class PiiScanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=0, max_length=200_000)
    location: str = Field(default="document", max_length=200)


class PiiScanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[ComplianceFinding] = Field(default_factory=list)
    contains_pii: bool = False
    contains_secrets: bool = False


class PiiScanTool(Tool[PiiScanInput, PiiScanOutput]):
    name = "pii_scan"
    description = "Deterministic PII and credential scan over supplied text."
    required_permission = "document:read"
    input_model = PiiScanInput
    output_model = PiiScanOutput

    async def _run(self, ctx: ToolContext, payload: PiiScanInput) -> PiiScanOutput:
        findings = scan_text(payload.text, location=payload.location)
        return PiiScanOutput(
            findings=findings,
            contains_pii=any(finding.detector in {"regex", "ner"} for finding in findings),
            contains_secrets=any(finding.detector == "secret" for finding in findings),
        )


__all__ = ["PiiScanOutput", "PiiScanTool", "mask_sensitive", "redact", "scan_text"]
