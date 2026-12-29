"""Rebuild the search index from every approved document.

Needed after changing the embedding model, and once for documents approved before
the index existed. With AGENTIC_EMBEDDING_PROVIDER=openai, all of their text is
sent to OpenAI again.
"""

from __future__ import annotations

import argparse
import asyncio

from agentic_layer.persistence.migrate import SchemaError
from agentic_layer.workflow.container import build_container


async def _run(tenant_id: str | None) -> int:
    failures = 0
    async with build_container() as container:
        documents = await container.approvals.approved_documents(tenant_id=tenant_id)
        for tenant, document_id in documents:
            try:
                passages = await container.vector_indexer.index_document(tenant, document_id)
                print(f"ok      {tenant}/{document_id}: {passages} passages")
            except Exception as exc:  # noqa: BLE001 - one bad document must not stop the rest
                failures += 1
                print(f"FAILED  {tenant}/{document_id}: {exc}")
    print(f"{len(documents) - failures} of {len(documents)} documents indexed")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild the search index")
    parser.add_argument("--tenant-id", help="only this tenant (default: all)")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args.tenant_id))
    except SchemaError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    raise SystemExit(main())
