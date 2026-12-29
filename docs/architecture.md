# Architecture notes

## Hexagonal layout

- **domain/** — Pydantic contracts, enums, quality rules, typed exceptions
- **application/** — ports (protocols), policies, `PdfIngestionProcessor`
- **adapters/** — fsspec, Docling, PyMuPDF, PaddleOCR, Tesseract, markdown, local stores, page rendering
- **integrations/** — Dagster, OpenMetadata, Kafka, Delta (non-blocking edges)

Dependencies point inward. Vendor SDK types never leave adapters.

## Responsibility boundaries

```text
Dagster                    PdfIngestionProcessor           OpenMetadata
────────                   ─────────────────────           ────────────
schedules                  retrieve / validate             catalog assets
sensors                    parser select + fallback        lineage
partitions                 selective OCR                   ownership/domain
backfills                  canonicalize                    tags/classifications
asset orchestration        markdown render decisions       quality metadata sync
orchestration retries      quality rules                   schema/contract meta
concurrency / checks       idempotency decisions
run metadata
```

OpenMetadata sync is independently retryable. Parsing success does not depend on it.

## Core data flow

```text
PDF
 │  fsspec stream + SHA-256 + security
 v
SourceArtifact
 │  inspect
 ├─ image-only ──────────────────────┐
 │                                   │
 └─ Docling ──(retry)──► PyMuPDF     │
              fallback               │
                   │                 │
                   └──── pages needing OCR ◄─┘
                              │
                         PaddleOCR
                              │ page fail only
                         Tesseract
                              │
                              v
                       ParsedDocument
                    (reading-order blocks)
                              │
                              v
                    VisualAssetExtractor
                 (bbox crops -> PNG assets)
                              │
                              v
                      CanonicalDocument  ◄── durable neutral SoT
                       /      |       \
              VisualAssets  Provenance  QualityReport
                       \      |       /
                              v
                      MarkdownArtifact (projection)
                              │
                      TableCsvExport (CSV + metadata)
                              │
                              v
                       ProcessingResult
```

## Parser normalization

### Docling (primary)

- Uses Docling’s `iterate_items()` so structure is preserved in reading order.
- Maps items to neutral block types: `title` / `heading` / `paragraph` / `list` / `table` / `code` / `caption` / `image_reference` / `chart_reference` / `complex_table_reference`.
- Tables become Markdown pipe tables via Docling table export.
- Pictures/charts keep page + bounding box (converted to top-left PDF coordinates for cropping).
- Page headers/footers are dropped from the body flow; footnotes are kept as paragraphs.

### PyMuPDF (fallback)

- Extracts text blocks with bounding boxes.
- Interleaves embedded images into reading order by `(y0, x0)`.
- Image regions use `get_image_rects` / `get_image_info` when available.

## Visual assets and Markdown

```text
Parsed visual block (bbox)
   -> PageRenderer.render_region(...)
   -> assets/<asset_id>.png
   -> CanonicalDocument.visual_assets + source_asset_id on block
   -> Markdown placeholder:
        <!-- visual-asset
        asset_id: …
        type: chart|image|figure|complex_table
        page: N
        path: ../assets/<asset_id>.png
        -->
        ![type](../assets/<asset_id>.png)
```

- Crops prefer the block bounding box; full-page render is the fallback (including OCR / scanned pages so RAG can still open the PNG).
- Markdown lives in `output/markdown/`, assets in `output/assets/`, so image links use `../assets/`.
- OCR text is kept in reading order next to those placeholders, wrapped in `<!-- ocr … -->`.
- Complex tables may emit both a pipe table and a visual placeholder.
- The renderer never invents semantic chart descriptions; placeholders stay stable for later multimodal enrichment.

## Table CSV export

After markdown rendering, table blocks (`table` / `complex_table_reference` with tabular text) are projected to:

```text
output/tables/<document_id>/
  <document_id>-pNNN-table-NNN.csv
  <document_id>.tables.json
```

This sidecar does not mutate `CanonicalDocument`, markdown, or visual assets.

### Table recovery (missed / scanned)

After parse + selective OCR, `TableStructureEnricher` runs PyMuPDF `find_tables()` to recover tables Docling missed. OCR no longer wipes existing table/figure blocks, and pages that already have usable parser text are not OCR’d again (this previously flattened appendix/scanned tables into a single paragraph).

## Independent control planes

1. **Transient retry** — exponential backoff + jitter  
2. **Parser/OCR fallback** — only after retry budget or unacceptable output  
3. **Forced reprocessing** — new `execution_version`, same document identity  

A retry never automatically implies fallback.
