# Beginner guide: from a PDF to approved document intelligence

This guide walks you through one complete journey of a single document, using a real
103-page file: **`iceAnnualReportFY2024.pdf`**, the ICE annual report.

> The report is not included in this repository. Save your own copy as
> `examples/iceAnnualReportFY2024.pdf`, or use any PDF and adapt the names below.
> Run every command from the repository root.

It has two halves, and they are deliberately separate:

| Half | What it does | Is it predictable? |
|---|---|---|
| **A. Ingestion** (`src/pdf_ingestion`) | PDF → `CanonicalDocument` + Markdown + table CSVs + cropped images | Yes — same input always gives the same output |
| **B. Agentic intelligence** (`src/agentic_layer`) | `CanonicalDocument` → classification, metadata, quality, PII, enrichment → human review → approved record in PostgreSQL | The reasoning is AI, but every *decision* is made by deterministic policy |

No prior knowledge of Dagster, Inngest, LangGraph or OpenMetadata is required.

```text
iceAnnualReportFY2024.pdf
   |
   |   ---------- Half A: deterministic ingestion ----------
   v
CanonicalDocument   <--- master record (JSON)
   | \
   |  \--> assets/*.png   (cropped charts, figures, complex tables)
   |  \--> tables/*.csv   (one file per extracted table + metadata index)
   +-----> markdown/*.md  (human/LLM-readable projection)
   |
   |   ---------- Half B: agentic intelligence ------------
   v
document.canonicalized (event)
   -> classification / metadata / quality / compliance / enrichment
   -> review policy -> (human review if needed)
   -> approved_document_intelligence row in PostgreSQL
   -> vector index, catalog, Delta, notifications
```

---

## Prerequisites

- Python **3.12+**
- A local **PostgreSQL** server (used by half B — there is no SQLite and no Docker anywhere)
- A terminal

```bash
python3 --version
pg_isready -h localhost -p 5432
```

---

# Half A — Deterministic ingestion

## Step 1 — Install everything into one virtual environment

Both halves share a single environment, so one `python` runs the whole platform.

```bash
uv sync --extra parsers --extra ocr --extra inngest --extra llm --extra observability --extra dev
source .venv/bin/activate
```

Check that both are importable:

```bash
python -c "import pdf_ingestion, agentic_layer; print('both installed')"
```

## Step 2 — Run the unit tests (fast confidence check)

These tests **mock** Docling/PaddleOCR so they run quickly and offline:

```bash
pytest tests/pdf_ingestion -q
```

Passing tests prove the decision logic works: Docling → PyMuPDF fallback, selective OCR,
idempotent replay, and that an OpenMetadata outage does not fail ingestion.

## Step 3 — Ingest the annual report

```bash
pdf-ingest \
  --document-id ice-annual-fy2024 \
  --source-uri "$(pwd)/examples/iceAnnualReportFY2024.pdf" \
  --output-dir ./output \
  -v
```

This takes about **three minutes** on a laptop — most of it is Docling analysing 103 pages
of layout. What happens under the hood:

1. The file is **streamed** to a temp path (not fully loaded into RAM).
2. **SHA-256** is computed while streaming.
3. Magic bytes must start with `%PDF-`.
4. ClamAV scans the file if `malware_scanner` is `clamd` (off by default, for local use).
5. A lightweight inspection decides text vs image-only.
6. Docling is tried first (reading-order items, tables, pictures); PyMuPDF is the fallback.
7. Figures and charts are **cropped** from page bounding boxes into `output/assets/`.
8. Only weak or scanned pages go through OCR.
9. Results are written under `--output-dir`: a directory or an `s3://bucket/prefix` URI.

The real summary printed for this document:

```json
{
  "document_id": "ice-annual-fy2024",
  "checksum": "ca5ec28b2b99fac101f80bf3c353811bfa5086c981a2e93a99ece427076ffad1",
  "page_count": 103,
  "parser_used": "docling",
  "OCR_page_count": 0,
  "visual_asset_count": 49,
  "table_csv_count": 25,
  "quality_outcome": "accepted",
  "canonical_document_location": "output/canonical/ice-annual-fy2024.v1.canonical.json",
  "markdown_location": "output/markdown/ice-annual-fy2024.md",
  "tables_location": "output/tables/ice-annual-fy2024",
  "processing_duration": 172559,
  "status": "accepted",
  "idempotent_replay": false
}
```

Read it like this: Docling handled the whole document (`parser_used: docling`), no page was
so degraded that it needed OCR (`OCR_page_count: 0`), 49 figures and complex tables were
cropped to PNG, and 25 tables were exported as CSV.

> If you see `Governance publish failed …` in the logs, that is OpenMetadata being
> unavailable. It is a warning, not a failure — ingestion still succeeds by design.

## Step 4 — Inspect the outputs

### 4.1 Canonical document (the source of truth)

```bash
less ./output/canonical/ice-annual-fy2024.v1.canonical.json
```

Look for:

- `pages` — page-level flags (`is_image_only`, `ocr_applied`, `has_embedded_images`, …)
- `blocks` — **reading-order** structure (`heading`, `paragraph`, `table`, `list`, `image_reference`, `caption`, …)
- `visual_assets` — stable `asset_id`s with optional bounding boxes
- `parser_provenance` / `ocr_provenance`
- `quality_report`

Healthy structured parses have **many blocks per page**, not one giant paragraph per page.

### 4.2 Markdown projection

```bash
less ./output/markdown/ice-annual-fy2024.md
```

Expect headings, paragraphs and lists in reading order, page markers
(`<!-- page-break: N -->`), pipe tables, and placeholders for figures — never invented
AI prose:

```markdown
<!-- visual-asset
asset_id: ice-annual-fy2024-p005-complex_table-001-8496fc1165
type: complex_table
page: 5
path: ../assets/ice-annual-fy2024-p005-complex_table-001-8496fc1165.png
-->
![complex_table](../assets/ice-annual-fy2024-p005-complex_table-001-8496fc1165.png)
```

OCR pages keep both the cropped page/figure PNG and the recognized text in reading order:

```markdown
<!-- visual-asset
asset_id: scanned-p001-figure-001-…
type: figure
page: 1
path: ../assets/scanned-p001-figure-001-….png
-->
![figure](../assets/scanned-p001-figure-001-….png)

<!-- ocr
page: 1
engine: paddleocr
-->
Recognized text from the scan…
```

> Image links use `../assets/...` because Markdown lives in `output/markdown/` while the
> PNGs live in `output/assets/`. Preview the file from its own folder so links resolve.

### 4.3 Visual assets and table CSVs

```bash
ls ./output/assets | grep ice-annual | head
ls ./output/tables/ice-annual-fy2024
less ./output/tables/ice-annual-fy2024/ice-annual-fy2024.tables.json
```

Each PNG is a **region crop** (when the parser provides a bounding box). Each table is a
`.csv`, and the sibling metadata index records page number, block id, headers, row/column
counts, checksum and CSV path. The CSVs are an **additional** projection — canonical,
markdown and asset outputs are unchanged by them.

## Step 5 — Understand idempotency (safe re-runs)

The idempotency key is:

```text
SHA256(file) + contract_version + parser_policy_version
```

Run the same command twice and the second run is an **idempotent hit** — no reparse. When
you genuinely want a new execution (for example after fixing table export), keep the same
document id and add `--force-reprocess`; that produces `execution_version = 2` rather than
inventing a second document identity.

## Step 6 — Permanent failures are not retried

```bash
echo 'not a pdf' > ./not-a-pdf.bin
pdf-ingest --document-id bad-001 --source-uri ./not-a-pdf.bin --output-dir ./output
```

Expect status `rejected`, a quarantine JSON under `./output/quarantine/`, and **no** retry
loop for invalid signature, malware, encryption, size or media type.

---

# Half B — The agentic intelligence layer

Half A stopped at a faithful, machine-readable copy of the document. It never asked *what
the document is* or *whether anyone should trust it*. That is what half B does.

## Step 7 — Create the PostgreSQL databases (once)

Two databases are needed: `agentic` for real runs and `agentic_test` for the test suite.

**Option A — your system PostgreSQL on port 5432.** One `sudo` command, because only a
PostgreSQL superuser can create a login role:

```bash
sudo -u postgres psql \
  -c "CREATE ROLE agentic LOGIN PASSWORD 'agentic';" \
  -c "CREATE DATABASE agentic OWNER agentic;" \
  -c "CREATE DATABASE agentic_test OWNER agentic;"
sudo -u postgres psql -d agentic -c "CREATE EXTENSION vector;"        # needs pgvector 0.8+
sudo -u postgres psql -d agentic_test -c "CREATE EXTENSION vector;"
```

**Option B — a PostgreSQL instance you own, on port 5433.** No `sudo`, no container, and
your system server is untouched. Data lives in `~/.local/share/agentic-pg`:

```bash
./scripts/pg.sh start     # initializes on first run, then starts and creates both databases
./scripts/pg.sh status
```

Use this when your Linux user has no PostgreSQL role and you would rather not touch the
system server. After a reboot, run `./scripts/pg.sh start` again.

## Step 8 — Configure and create the tables

```bash
cp .env.example .env      # edit the three URLs if you chose option B (port 5433)
agentic-initdb
```

You should see the five application tables listed:

```text
Database ready: postgresql+asyncpg://agentic:***@localhost:5433/agentic
  - approved_document_intelligence
  - document_processing_runs
  - emitted_events
  - review_tasks
  - agent_results
```

## Step 9 — Run the agentic layer on the annual report

```bash
python -m agentic_layer.scripts.run_local_flow \
  --canonical output/canonical/ice-annual-fy2024.v1.canonical.json \
  --tenant acme
```

No API key is needed: the default model provider is a **stub** that produces real,
schema-valid outputs from simple rules, so you can see the entire machine work offline.

The output is annotated below.

```text
0. Environment
canonical     : /…/project/output/canonical/ice-annual-fy2024.v1.canonical.json
database      : postgresql+asyncpg://agentic:***@localhost:5433/agentic
llm provider  : stub
```

Always check this block first: it tells you which document and which database you are
actually about to touch. Passwords are masked.

```text
1. Dagster handoff: document.canonicalized
document_id   : ice-annual-fy2024
run_id        : run-86470507acd666788d4cf741
idempotency   : 86470507acd666788d4cf741...
pages         : 103
deterministic quality: 0.8
emitted       : True (duplicate suppressed: True)
```

The handoff event carries **references only** — ids, URIs, checksum, page count — never the
document body. `duplicate suppressed: True` is the outbox at work: publishing the same
event twice cannot start a second pipeline, because the key is derived from the file's
checksum.

```text
2-4. Inngest workflow + LangGraph reasoning + persistence
  step: create-processing-run
  step: invoke-langgraph
  step: persist-agentic-result
  step: emit-agentic-completed
  step: persist-approved-intelligence
  step: emit-approved
```

Each line is a **durable step**. If the process died after `persist-agentic-result`, a
retry would resume from the next step instead of re-running the model.

```text
LangGraph result
  document_type : annual_report (confidence 0.79)
  title         : pdf-ice-annual-fy2024-u3uc42i6
  quality       : 0.9 -> PASS
  compliance    : ALLOW (risk 0.0, 0 findings)
  topics        : ['year', 'over', 'criminal', 'enforcement', 'agency', 'mission']
  tokens        : 7668 across 4 calls
```

The document was correctly identified as an annual report. The title looks like a filename
because the stub model has no real language understanding — switch to a real model
(step 12) and this becomes a proper title. Compliance found no PII or secrets.

```text
5-8. Review policy, approval and events
status        : APPROVED
disposition   : AUTO_APPROVE
risk_score    : 0.0835
review_id     : None
intelligence  : int-648e821d30d74a9eb6b5
```

This is the important part: **the model did not decide this.** Deterministic policy code
combined classification confidence, quality and compliance risk into a score of 0.0835,
compared it with the configured thresholds, and auto-approved.

```text
9-10. Downstream consumers (independent, idempotent)
  vector-indexing  {'indexed': True, 'vectors': 1}
  catalog-sync     {'synchronized': True}
  delta-write      {'written': True}
  notifications    {'notified': True}

Audit log (tool calls)
  get_document_pages       1
  pii_scan                11
  resolve_company          1
  search_taxonomy          1
  semantic_search          1
```

Every tool call an agent made is logged. Agents never get SQL, a shell or generic HTTP —
only this closed set of narrow, typed tools.

## Step 10 — Look at what was stored

```bash
./scripts/pg.sh psql                                         # option B, port 5433
psql "postgresql://agentic:agentic@localhost:5432/agentic"   # option A, port 5432
```

```sql
-- what ran
SELECT run_id, document_id, status, page_count, deterministic_quality_score
FROM document_processing_runs;

-- what the agents concluded (JSONB stays queryable)
SELECT result->'classification'->>'document_type' AS doc_type,
       result->'quality'->>'score'                AS quality,
       risk_score, recommended_disposition, total_tokens
FROM agent_results;

-- the final approved record, with every metadata layer preserved
SELECT document_type, approval_mode, approved_by, jsonb_pretty(metadata_layers)
FROM approved_document_intelligence;
```

`\dt` shows nine tables. Four of them (`checkpoints`, `checkpoint_blobs`,
`checkpoint_writes`, `checkpoint_migrations`) belong to LangGraph: this run wrote **52
checkpoints**, which is what makes the reasoning resumable after a crash.

## Step 11 — See the human-review path

The report auto-approved because every threshold was met. To watch the review branch on the
same document, raise one threshold for a single run:

```bash
AGENTIC_CLASSIFICATION_CONFIDENCE_THRESHOLD=0.85 \
python -m agentic_layer.scripts.run_local_flow \
  --canonical output/canonical/ice-annual-fy2024.v1.canonical.json \
  --review-decision APPROVED_WITH_EDITS \
  --human-edits '{"department": "Finance", "title": "ICE Annual Report FY2024"}'
```

Two extra durable steps appear — `create-review-task` and `wait-for-review` — and the
verdict becomes `HUMAN_REVIEW` with the reason `classification_confidence<0.85`.

The reviewer's correction does **not** overwrite the AI's answer. Metadata lives in five
layers that never destroy each other:

```text
source_metadata < deterministic_metadata < agent_extracted_metadata
                < agent_enriched_metadata < human_approved_metadata
```

```sql
SELECT metadata_layers -> 'human_approved_metadata' ->> 'title' AS human_title,
       metadata_layers -> 'agent_extracted_metadata' ->> 'title' AS ai_title
FROM approved_document_intelligence;
```

Both values are there — which is exactly what you need later to measure how often the AI
was wrong, and about what.

In production a reviewer never sets an environment variable. They call the API:

```bash
uvicorn agentic_layer.api.server:app --port 8000    # in another terminal

# Key from: agentic-create-key --reviewer-id jane.doe --tenant-id acme
curl localhost:8000/api/reviews -H "Authorization: Bearer $REVIEW_API_KEY"
curl -X POST localhost:8000/api/reviews/<review_id>/decision \
  -H "Authorization: Bearer $REVIEW_API_KEY" \
  -H 'content-type: application/json' \
  -d '{"decision": "APPROVED_WITH_EDITS",
       "human_edits": {"department": "Finance"}}'
```

## Step 12 — Switch to a real model (optional)

```bash
export OPENAI_API_KEY=sk-...
python -m agentic_layer.scripts.run_local_flow \
  --canonical output/canonical/ice-annual-fy2024.v1.canonical.json \
  --llm-provider openai
```

Nothing else changes. Every model response is still validated against a Pydantic schema; a
schema failure triggers one repair attempt and then degrades to a review-forcing fallback,
so a confused model can never write unvalidated data into your catalog.

## Step 13 — Test and measure

```bash
pytest                 # runs against the real agentic_test database
agentic-eval           # scores a labelled dataset
```

The evaluation harness reports classification accuracy, PII precision/recall,
quality-recommendation accuracy, auto-approval rate, **false** auto-approval rate, latency
and cost per document. The false auto-approval rate is the number to watch: it is how often
the system approved something a human would have rejected. Add your own labelled cases to
`src/agentic_layer/evaluation/dataset.jsonl`.

## Step 14 — Open Dagster, Inngest and Phoenix

The CLI you used above is enough to *run* the ICE report. These three UIs let you *watch*
the same run: assets, durable steps, and model traces. They are optional. Nothing is
containerized.

Install the extras once:

```bash
uv sync --extra parsers --extra ocr --extra dagster --extra inngest --extra observability --extra dev
```

| Tool | URL | What you look at for this PDF |
|---|---|---|
| **Dagster** | http://localhost:3000 | asset `canonical_pdf_document` + job `document_pipeline` |
| **Inngest** | http://localhost:8288 | function `agentic-pipeline` and its durable steps |
| **Phoenix** | http://localhost:6006 | trace `document.agentic_pipeline` (LLM + tool spans) |
| Review API | http://localhost:8000/docs | human review, if policy required it |

```text
Dagster  owns parsing and the handoff event
Inngest  owns retries, the review wait, and downstream fan-out
Phoenix  shows what LangGraph did inside one invocation
```

### 14.1 Phoenix (traces)

Phoenix is empty until you run with tracing **on**, and Phoenix must already be listening.

```bash
python -m phoenix.server.main serve          # leave running; open http://localhost:6006
```

In Phoenix pick project **`agentic-layer`**. Then:

```bash
platform-run --skip-ingest --otel --document-id ice-annual-fy2024
```

Open **Traces** → `document.agentic_pipeline`. If nothing appears, you omitted `--otel`
or Phoenix started after the run.

For traces coming from Inngest, set `AGENTIC_OTEL_ENABLED=true` in `.env` and restart
`uvicorn`.

### 14.2 Inngest (invoke `agentic-pipeline`)

`platform-run` does **not** show up in Inngest. Start the API and the Inngest CLI, then
send the ICE event:

```bash
# terminal 1
uvicorn agentic_layer.api.server:app --reload --port 8000

# terminal 2
npx inngest-cli@latest dev -u http://localhost:8000/api/inngest

# terminal 3 — this is what creates a Run in the UI
platform-inngest-send --fresh --canonical output/canonical/ice-annual-fy2024.v1.canonical.json
```

Open **http://localhost:8288 → Runs**. Event name: `document.canonicalized`.
`--fresh` avoids Inngest skipping a duplicate idempotency key.

To paste into Inngest → **Send event**:

```bash
platform-inngest-send --print-only --canonical output/canonical/ice-annual-fy2024.v1.canonical.json
```

### 14.3 Dagster (ingestion assets)

```bash
dagster dev -m data_platform.dagster_defs
```

Open **http://localhost:3000**.

1. Open **Jobs** → `document_pipeline` (default: `examples/sample_report.pdf`; set `source_uri` and
   `document_id` in the Launchpad to use the ICE report).
2. Click **Materialize all** / **Launch run**.
3. `canonical_pdf_document` writes `output/canonical/<document_id>.v1.canonical.json`.
4. `agentic_handoff` emits `document.canonicalized` to Inngest.

### 14.4 First-time order

```text
1. Start PostgreSQL and platform-initdb / agentic-initdb
2. Phoenix          python -m phoenix.server.main serve     → :6006
3. API              uvicorn agentic_layer.api.server:app --port 8000
4. Inngest CLI      npx inngest-cli@latest dev -u http://localhost:8000/api/inngest  → :8288
5. Dagster          dagster dev -m data_platform.dagster_defs   → :3000
6. In Dagster, materialize document_pipeline
7. In Inngest, open the agentic-pipeline run
8. In Phoenix, open document.agentic_pipeline
```

If you only want the console walkthrough, skip this step and stay on `platform-run` /
`run_local_flow`.

---

## Configuration cheat sheet

Ingestion (prefix `PDF_INGEST_`, or `config/ingestion.yaml`):

| Setting | Meaning |
|---|---|
| `max_file_bytes` | Reject oversized PDFs |
| `retry_max_attempts` | Transient retries (not fallback) |
| `max_concurrent_ocr_pages` | Bound OCR parallelism |
| `page_render_dpi` | DPI for OCR renders and visual crops |
| `min_ocr_confidence` | Accept/reject OCR page text |
| `min_doc_text_chars` | Quality / parser acceptability floor |

Agentic layer (prefix `AGENTIC_`, or `.env`):

| Setting | Default | Meaning |
|---|---|---|
| `AGENTIC_DATABASE_URL` | `postgresql+asyncpg://agentic:agentic@localhost:5432/agentic` | application database |
| `AGENTIC_CHECKPOINT_DATABASE_URL` | same database, `psycopg` driver | LangGraph checkpoints |
| `AGENTIC_LLM_PROVIDER` | `stub` | `stub` (offline) or `openai` |
| `AGENTIC_CLASSIFICATION_CONFIDENCE_THRESHOLD` | `0.75` | below this → human review |
| `AGENTIC_QUALITY_SCORE_THRESHOLD` | `0.70` | below this → human review |
| `AGENTIC_OTEL_ENABLED` | `false` | send traces to Phoenix at :6006 |
| `AGENTIC_INNGEST_BASE_URL` | `http://localhost:8288` | Inngest dev server |

---

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `INVALID_PDF_SIGNATURE` | File is not a PDF | Check the source file |
| `FILE_SIZE_VIOLATION` | File too large | Raise `max_file_bytes` |
| `parser_used: none` / rejected | Image-only OCR failed | Install OCR extras; check page images |
| One paragraph block per page | Stale output from an old run | Re-run with `--force-reprocess` |
| Broken image links in Markdown preview | Opening `.md` outside `output/markdown/` | Preview from that folder so `../assets/` resolves |
| `Governance publish failed` | OpenMetadata unavailable | Safe to ignore; ingestion still succeeded |
| `role "<you>" does not exist` | No PostgreSQL role for your Linux user | Use step 7 option A or option B |
| `password authentication failed for user "agentic"` | `.env` does not match your database | Check the port (5432 vs 5433) and the password |
| `Database schema is at …` | Migrations have not been applied | Run `platform-initdb` |
| `Could not reach PostgreSQL` from `agentic-initdb` | Server not running | `pg_isready`, or `./scripts/pg.sh start` |
| Agentic run prints nothing new on a re-run | Idempotent replay | Expected; use `agentic-initdb --drop` to start clean |
| Title looks like a filename | The stub model is in use | Set `AGENTIC_LLM_PROVIDER=openai` (step 12) |
| Phoenix UI empty | `AGENTIC_OTEL_ENABLED` is false, or Phoenix started after the run | Step 14.1: start Phoenix first, then `--skip-ingest` with tracing on |
| Inngest has no app | uvicorn not running, or CLI started first | Start uvicorn on :8000, *then* `npx inngest-cli@latest dev …` |
| `dagster` command missing | extra not installed | `uv sync --extra dagster` |

---

## Mental model to remember

1. **CanonicalDocument** is the product of half A; Markdown, CSVs and PNGs are projections of it.
2. **The agentic layer never re-reads the PDF** — it starts from the canonical JSON.
3. **The model proposes; deterministic policy decides.** Confidence is evidence, not a verdict.
4. **Every retry, pause and side effect has exactly one owner:** Dagster owns deterministic
   data processing, Inngest owns durable and business workflow, LangGraph owns bounded
   AI reasoning.
5. **Nothing is overwritten.** AI answers, human corrections and the approved value all
   survive side by side, which is what makes the system auditable and improvable.

When those five sentences are clear, you understand the platform.
