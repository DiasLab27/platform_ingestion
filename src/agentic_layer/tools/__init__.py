"""The complete, closed set of capabilities available to the agents."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentic_layer.tools.base import AuditLog, Tool, ToolContext, ToolError
from agentic_layer.tools.document_store import CanonicalDocumentStore, CanonicalView
from agentic_layer.tools.document_tools import GetDocumentPagesTool, GetDocumentSectionTool
from agentic_layer.tools.entity_tools import (
    LookupGeographyTool,
    ResolveCompanyTool,
    ResolveSupplierTool,
)
from agentic_layer.tools.pii_scanner import PiiScanTool, scan_text
from agentic_layer.tools.search_tools import (
    GetRelatedDocumentsTool,
    InMemorySemanticIndex,
    SemanticIndex,
    SemanticSearchTool,
)
from agentic_layer.tools.taxonomy_tools import LookupPolicyTool, SearchTaxonomyTool


@dataclass(slots=True)
class Toolbox:
    """Bound tool instances shared by every node in a run."""

    audit_log: AuditLog
    document_store: CanonicalDocumentStore
    get_document_pages: GetDocumentPagesTool
    get_document_section: GetDocumentSectionTool
    search_taxonomy: SearchTaxonomyTool
    lookup_policy: LookupPolicyTool
    resolve_company: ResolveCompanyTool
    resolve_supplier: ResolveSupplierTool
    lookup_geography: LookupGeographyTool
    semantic_search: SemanticSearchTool
    get_related_documents: GetRelatedDocumentsTool
    pii_scan: PiiScanTool

    @classmethod
    def build(
        cls,
        *,
        document_root: str | Path | None = None,
        storage_options: dict[str, Any] | None = None,
        document_store: CanonicalDocumentStore | None = None,
        semantic_index: SemanticIndex | None = None,
        audit_log: AuditLog | None = None,
    ) -> Toolbox:
        log = audit_log or AuditLog()
        store = document_store or CanonicalDocumentStore(
            root=document_root, storage_options=storage_options
        )
        index = semantic_index or InMemorySemanticIndex()
        return cls(
            audit_log=log,
            document_store=store,
            get_document_pages=GetDocumentPagesTool(store, audit_log=log),
            get_document_section=GetDocumentSectionTool(store, audit_log=log),
            search_taxonomy=SearchTaxonomyTool(audit_log=log),
            lookup_policy=LookupPolicyTool(audit_log=log),
            resolve_company=ResolveCompanyTool(audit_log=log),
            resolve_supplier=ResolveSupplierTool(audit_log=log),
            lookup_geography=LookupGeographyTool(audit_log=log),
            semantic_search=SemanticSearchTool(index, audit_log=log),
            get_related_documents=GetRelatedDocumentsTool(index, audit_log=log),
            pii_scan=PiiScanTool(audit_log=log),
        )

    def all_tools(self) -> list[Tool]:
        return [
            self.get_document_pages,
            self.get_document_section,
            self.search_taxonomy,
            self.lookup_policy,
            self.resolve_company,
            self.resolve_supplier,
            self.lookup_geography,
            self.semantic_search,
            self.get_related_documents,
            self.pii_scan,
        ]


__all__ = [
    "AuditLog",
    "CanonicalDocumentStore",
    "CanonicalView",
    "SemanticIndex",
    "Tool",
    "ToolContext",
    "ToolError",
    "Toolbox",
    "scan_text",
]
