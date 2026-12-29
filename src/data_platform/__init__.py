"""End-to-end document data platform.

Combines two layers that stay independent inside this package:

* ``pdf_ingestion`` — deterministic PDF → CanonicalDocument
* ``agentic_layer`` — bounded AI reasoning over that canonical document

The public entrypoint is ``platform-run``.
"""

__version__ = "0.1.0"
