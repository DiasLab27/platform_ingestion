"""Reference data backing the controlled tools.

In production these come from the enterprise catalog, MDM and policy stores. They
are kept here as a small, deterministic fixture so the whole flow runs offline.
"""

from __future__ import annotations

from typing import Any

from agentic_layer.versions import TAXONOMY_VERSION

TAXONOMY: list[dict[str, Any]] = [
    {
        "document_type": "annual_report",
        "category": "finance",
        "path": ["finance", "reporting", "annual_report"],
        "keywords": ["annual report", "fiscal year", "financial statements", "audit"],
    },
    {
        "document_type": "invoice",
        "category": "finance",
        "path": ["finance", "accounts_payable", "invoice"],
        "keywords": ["invoice", "amount due", "bill to", "vat", "purchase order"],
    },
    {
        "document_type": "contract",
        "category": "legal",
        "path": ["legal", "agreements", "contract"],
        "keywords": ["agreement", "party", "term", "governing law", "counterparty"],
    },
    {
        "document_type": "policy",
        "category": "governance",
        "path": ["governance", "policies", "policy"],
        "keywords": ["policy", "shall", "compliance", "procedure", "standard"],
    },
    {
        "document_type": "research_paper",
        "category": "research",
        "path": ["research", "publications", "paper"],
        "keywords": ["abstract", "we propose", "related work", "references", "experiments"],
    },
    {
        "document_type": "technical_manual",
        "category": "operations",
        "path": ["operations", "documentation", "manual"],
        "keywords": ["installation", "configuration", "troubleshooting", "specification"],
    },
    {
        "document_type": "hr_document",
        "category": "people",
        "path": ["people", "hr", "employee_document"],
        "keywords": ["employee", "salary", "onboarding", "performance review"],
    },
    {
        "document_type": "unknown",
        "category": "uncategorized",
        "path": ["uncategorized"],
        "keywords": [],
    },
]

APPROVED_DOCUMENT_TYPES: frozenset[str] = frozenset(item["document_type"] for item in TAXONOMY)

POLICIES: dict[str, dict[str, Any]] = {
    "pii_handling": {
        "policy_id": "pii_handling",
        "title": "PII handling",
        "summary": "Documents containing direct identifiers require review before indexing.",
        "mandatory_review_severities": ["HIGH", "CRITICAL"],
        "version": "1.2.0",
    },
    "secret_handling": {
        "policy_id": "secret_handling",
        "title": "Credential handling",
        "summary": "Any detected credential quarantines the document immediately.",
        "mandatory_review_severities": ["MEDIUM", "HIGH", "CRITICAL"],
        "version": "1.1.0",
    },
    "retention": {
        "policy_id": "retention",
        "title": "Retention",
        "summary": "Financial records retained 7 years; HR records 10 years.",
        "mandatory_review_severities": [],
        "version": "1.0.0",
    },
}

COMPANIES: list[dict[str, Any]] = [
    {"id": "org-0001", "name": "Contoso Ltd", "aliases": ["contoso", "contoso limited"],
     "industry": "manufacturing", "country": "US"},
    {"id": "org-0002", "name": "Fabrikam Inc", "aliases": ["fabrikam"],
     "industry": "logistics", "country": "DE"},
    {"id": "org-0003", "name": "Northwind Traders", "aliases": ["northwind"],
     "industry": "retail", "country": "UK"},
    {"id": "org-0004", "name": "U.S. Immigration and Customs Enforcement",
     "aliases": ["ice", "u.s. immigration and customs enforcement"],
     "industry": "public_sector", "country": "US"},
]

SUPPLIERS: list[dict[str, Any]] = [
    {"id": "sup-1001", "name": "Contoso Ltd", "aliases": ["contoso"], "status": "active",
     "risk_tier": "low"},
    {"id": "sup-1002", "name": "Fabrikam Inc", "aliases": ["fabrikam"], "status": "active",
     "risk_tier": "medium"},
    {"id": "sup-1003", "name": "Tailspin Toys", "aliases": ["tailspin"], "status": "inactive",
     "risk_tier": "high"},
]

REGIONS: dict[str, str] = {
    "US": "North America",
    "DE": "Europe",
    "UK": "Europe",
    "FR": "Europe",
    "JP": "Asia Pacific",
}

KNOWLEDGE_BASE: list[dict[str, Any]] = [
    {
        "document_id": "kb-annual-report-2023",
        "title": "Annual Report FY2023",
        "document_type": "annual_report",
        "text": "fiscal year budget appropriations enforcement removals detention statistics",
    },
    {
        "document_id": "kb-supplier-policy",
        "title": "Supplier Onboarding Policy",
        "document_type": "policy",
        "text": "supplier onboarding due diligence risk tier approval procurement",
    },
    {
        "document_id": "kb-rag-survey",
        "title": "Retrieval Augmented Generation Survey",
        "document_type": "research_paper",
        "text": "retrieval augmented generation embeddings vector search language models",
    },
]

__all__ = [
    "APPROVED_DOCUMENT_TYPES",
    "COMPANIES",
    "KNOWLEDGE_BASE",
    "POLICIES",
    "REGIONS",
    "SUPPLIERS",
    "TAXONOMY",
    "TAXONOMY_VERSION",
]
