# Agentic Intelligence Layer

A production-oriented reasoning layer that starts **after** the existing PDF ingestion
pipeline has produced a `CanonicalDocument`. It classifies the document, extracts and
validates business metadata, judges extraction quality, scans for PII and secrets,
enriches it with enterprise context, routes it through human review when policy says so,
and finally publishes it downstream.

The code lives in `src/agentic_layer`. It only *reads* the canonical JSON files that
`pdf_ingestion` writes. Run every command below from the repository root.

---

## 1. The idea in one picture

```text
  Dagster                     Inngest                          LangGraph
  ───────                     ───────                          ─────────
  canonicalize PDF            durable workflow                 bounded reasoning
  persist canonical  ──────►  retries / waits / approvals ───► classification
  emit event                  concurrency + fan-out            metadata (+ repair)
       │                            │                          quality
       │                            │                          compliance
       ▼                            ▼                          enrichment
  document.canonicalized      document.approved                finalize
                                    │
                                    ├─► vector indexing
                                    ├─► OpenMetadata sync
                                    ├─► Delta write
                                    └─► notifications
```

**The rule that keeps this maintainable:** every retry, pause, side effect and state
transition has exactly one owner.

| Situation | Owner |
| --- | --- |
| Parsing / OCR failure | Dagster |
| Bad extraction needing a rerun | Dagster (via `document.reprocess.requested`) |
| Malformed LLM output | LangGraph node validation |
| Semantic correction loop | LangGraph (hard-capped) |
| Temporary LangGraph invocation failure | Inngest |
| Business approval wait, reviewer timeout | Inngest |
| Vector DB / OpenMetadata failure | Downstream Inngest consumer |

---

## 2. Quick start (no Docker, no API key)

You need two things on your machine: **Python 3.12** and a **local PostgreSQL server**.
There is no container and no SQLite anywhere — the same database engine runs the demo, the
tests and production. You do *not* need an LLM API key: the default model provider is a
deterministic **stub** that produces real, schema-valid outputs from simple rules.

### 2.1 Create the database (once)

Two databases are needed: `agentic` for real runs and `agentic_test` for the test suite.

**Option A — use the system PostgreSQL server on port 5432.** Requires one `sudo`
command, because only a PostgreSQL superuser can create a login role:

```bash
pg_isready -h localhost -p 5432

sudo -u postgres psql \
  -c "CREATE ROLE agentic LOGIN PASSWORD 'agentic';" \
  -c "CREATE DATABASE agentic OWNER agentic;" \
  -c "CREATE DATABASE agentic_test OWNER agentic;"
sudo -u postgres psql -d agentic -c "CREATE EXTENSION vector;"        # needs pgvector 0.8+
sudo -u postgres psql -d agentic_test -c "CREATE EXTENSION vector;"
```

**Option B — run a PostgreSQL instance you own, on port 5433.** No `sudo`, no container,
and the system server is left untouched. The data lives in
`~/.local/share/agentic-pg`:

```bash
./scripts/pg.sh start      # initializes on first run, then starts and creates both databases
./scripts/pg.sh status
./scripts/pg.sh psql       # an interactive shell on the agentic database
./scripts/pg.sh stop       # after a reboot, run start again
```

Both options use the same credentials; only the port differs. Whichever you pick, put the
matching URL in `.env` in step 2.3. If your PostgreSQL uses different credentials
entirely, just use your own URL there.

### 2.2 Install

```bash
uv sync --extra parsers --extra ocr --extra inngest --extra llm --extra observability --extra dev
source .venv/bin/activate
```

### 2.3 Configure and create the tables

```bash
cp .env.example .env                     # edit if your credentials differ
python -m agentic_layer.scripts.init_db
```

### 2.4 Run the full flow

```bash
python -m agentic_layer.scripts.run_local_flow
```

Each stage prints what it decided: the handoff event, the durable steps, the LangGraph
result, the review policy verdict, the events emitted and the downstream consumers.
Try a different reviewer decision:

```bash
python -m agentic_layer.scripts.run_local_flow --review-decision REJECTED
python -m agentic_layer.scripts.run_local_flow \
    --review-decision APPROVED_WITH_EDITS \
    --human-edits '{"department": "Procurement"}'
```

Run the tests (they use the `agentic_test` database):

```bash
pytest
```

---

## 3. End-to-end walkthrough with a real PDF

This is the complete journey of one document, from a PDF on disk to an approved,
queryable intelligence record in PostgreSQL. The example uses a 103-page annual report that
is not included in this repository; substitute any PDF.

### Stage 1 — Ingest the PDF (existing pipeline, unchanged)

```bash
pdf-ingest \
  --document-id ice-annual-fy2024 \
  --source-uri "$(pwd)/examples/iceAnnualReportFY2024.pdf" \
  --output-dir output
```

This produces, under `output/`:

| Path | Contents |
| --- | --- |
| `canonical/ice-annual-fy2024.v1.canonical.json` | the canonical document — the only input the agentic layer reads |
| `markdown/` | human-readable rendering |
| `tables/` | one CSV per table plus metadata |
| `assets/` | extracted images and complex-table snapshots |

### Stage 2 — Run the agentic layer on that canonical document

```bash
python -m agentic_layer.scripts.run_local_flow \
  --canonical output/canonical/ice-annual-fy2024.v1.canonical.json \
  --tenant acme
```

What happens, in order:

1. **Dagster handoff** builds `document.canonicalized` from the canonical file: ids,
   URIs, checksum, page count and a deterministic quality score. Publishing it twice is a
   no-op, because the idempotency key is derived from the content checksum.
2. **The workflow** creates the processing run row and calls LangGraph.
3. **LangGraph** classifies the document, extracts and validates metadata, scores quality,
   scans for PII and secrets, and enriches it — using only the bounded excerpt it pulls
   through document tools.
4. **The review policy** turns those results into a verdict. A long report with
   low-confidence classification lands in `PENDING_REVIEW` rather than being auto-approved.
5. **Human review** is simulated by the demo (`--review-decision`), the edits are merged
   into their own metadata layer, and `document.approved` is emitted.
6. **Downstream consumers** index, catalog, write and notify — each independently.

The run auto-approves when every threshold is met. To see the human-review branch on the
same document, raise one threshold for a single run:

```bash
AGENTIC_CLASSIFICATION_CONFIDENCE_THRESHOLD=0.85 \
python -m agentic_layer.scripts.run_local_flow \
  --canonical output/canonical/ice-annual-fy2024.v1.canonical.json \
  --review-decision APPROVED_WITH_EDITS \
  --human-edits '{"department": "Finance", "title": "ICE Annual Report FY2024"}'
```

Two extra durable steps appear (`create-review-task`, `wait-for-review`), and the reviewer
title is stored *next to* the AI title rather than replacing it.

### Stage 3 — Inspect the result in PostgreSQL

```bash
./scripts/pg.sh psql                                   # option B, port 5433
psql "postgresql://agentic:agentic@localhost:5432/agentic"   # option A, port 5432
```

```sql
-- what ran
SELECT run_id, document_id, status, page_count, deterministic_quality_score
FROM document_processing_runs ORDER BY created_at DESC LIMIT 5;

-- what the agents concluded (JSONB stays queryable)
SELECT result->'classification'->>'document_type' AS doc_type,
       result->'quality'->>'score'                AS quality,
       risk_score,
       recommended_disposition
FROM agent_results ORDER BY created_at DESC LIMIT 5;

-- why a human was asked
SELECT review_id, status, decision, review_reasons FROM review_tasks;

-- the final approved record, with every metadata layer preserved
SELECT document_type, approval_mode, approved_by,
       jsonb_pretty(metadata_layers)
FROM approved_document_intelligence;
```

---

## 4. What actually happens, step by step

### Step 1 — Dagster emits the handoff event

Canonicalization is already implemented; this layer only adds the emission that happens
*after* the canonical document is durably persisted.

```python
from agentic_layer.dagster_handoff import CanonicalizedEventEmitter

event = await emitter.emit_from_path("output/canonical/doc-123.json")
```

The event carries **references and metadata only** — never the document body:

```text
document_id · run_id · tenant_id · source_uri · canonical_uri · text_uri
mime_type · schema_version · checksum_sha256 · page_count
deterministic_quality_score · lineage · metadata
```

Emission is idempotent. The key is derived from
`document_id + checksum_sha256 + pipeline_version`, so re-running a Dagster partition
cannot start a second pipeline for the same content.

A ready-made Dagster asset lives in `dagster_handoff/assets.py`.

### Step 2 — Inngest runs the outer workflow

`workflow/service.py` holds the workflow body; `inngest_app/functions.py` is a thin
binding. Each numbered item below is a **durable step** that is memoized on retry:

1. validate the event with Pydantic
2. create or retrieve the idempotent processing run
3. invoke LangGraph
4. persist the `AgenticResult`
5. run the deterministic business-review policy
6. no review needed → finalize
7. review needed → create task, emit `document.review.requested`, **wait** for
   `document.review.completed`, merge approved edits into their own layer
8. persist the approved canonical intelligence record
9. emit `document.approved`
10. independent functions handle indexing, catalog sync, Delta write and notifications

The workflow is written against a small `StepRunner` protocol, so the exact same code
path runs in tests and in the demo (`LocalStepRunner`) and in production
(`InngestStepRunner`).

### Step 3 — LangGraph does the reasoning

```text
START → load_context → classification → metadata → metadata_validation
      → quality → compliance → enrichment → finalize → END
```

Conditional paths, all bounded:

| From | Condition | Goes to |
| --- | --- | --- |
| `classification` | confidence below threshold, first attempt | `classification` (once) |
| `metadata_validation` | invalid, attempts remaining | `metadata_repair` |
| `quality` | recommendation is `REPROCESS` | `finalize` (skip the rest) |
| `compliance` | disposition is `QUARANTINE` | `finalize` (skip enrichment) |

State holds **references plus AI outputs**, never the PDF and never the full text — only
a bounded excerpt fetched through document tools. `run_id` is the LangGraph `thread_id`,
and checkpoints go to Postgres when `AGENTIC_CHECKPOINT_DATABASE_URL` is set.

Each node in one line:

- **load_context** — fetch a bounded excerpt and compute deterministic ingestion metrics.
- **classification** — approved-taxonomy only; out-of-taxonomy labels are downgraded.
- **metadata** — extract business metadata, then resolve entities against master data.
- **metadata_validation** — deterministic checks (no model call, so it is reproducible).
- **metadata_repair** — one targeted fix pass driven by the validation report.
- **quality** — deterministic metrics fused with a semantic judgement; obviously broken
  extraction returns `REPROCESS` without calling the model at all.
- **compliance** — regex/NER/secret scanners produce candidates, the model judges them in
  context, and deterministic policy decides the disposition.
- **enrichment** — retrieval-backed topics, organizations, regions and linked entities.
- **finalize** — assemble `AgenticResult` and apply review policy.

### Step 4 — Human review

Review is owned by Inngest, not by LangGraph: the graph always finishes first.

```bash
# List what is waiting
# Key from: agentic-create-key --reviewer-id jane.doe --tenant-id acme
curl localhost:8000/api/reviews -H "Authorization: Bearer $REVIEW_API_KEY"

# Submit a decision (this emits document.review.completed, which wakes the workflow)
curl -X POST localhost:8000/api/reviews/<review_id>/decision \
  -H "Authorization: Bearer $REVIEW_API_KEY" \
  -H 'content-type: application/json' \
  -d '{"decision": "APPROVED_WITH_EDITS",
       "human_edits": {"department": "Procurement"}}'
```

Decisions: `APPROVED`, `APPROVED_WITH_EDITS`, `REJECTED`, `REQUEST_REPROCESSING`.

Metadata is stored in five separate layers that never overwrite each other:

```text
source_metadata < deterministic_metadata < agent_extracted_metadata
                < agent_enriched_metadata < human_approved_metadata
```

The AI prediction is always retained verbatim alongside the human override and the final
approved value.

### Step 5 — Review policy

Deterministic code in `policy/review_policy.py`, with configurable thresholds:

```text
classification confidence below threshold  → review
metadata confidence below threshold        → review
critical metadata unresolved               → review
quality score below threshold              → review
OCR failure                                → reprocess (Dagster)
compliance risk above threshold            → review
secret detected                            → quarantine + mandatory review
```

Raw model confidence is treated as evidence, never as a calibrated probability.

---

## 5. Running the full stack (Dagster, Inngest, Phoenix)

Everything runs as a local process; nothing is containerized. Use **one terminal per
service**, then open the URLs.

```bash
# extras (once)
uv sync --extra parsers --extra ocr --extra dagster --extra inngest --extra observability

# Terminal 1 — Phoenix traces
python -m phoenix.server.main serve
# → http://localhost:6006

# Terminal 2 — API + Inngest serve endpoint + review API
uvicorn agentic_layer.api.server:app --reload --port 8000
# → http://localhost:8000/health  and  http://localhost:8000/docs

# Terminal 3 — Inngest dev UI (Node / npx only for this CLI)
npx inngest-cli@latest dev -u http://localhost:8000/api/inngest
# → http://localhost:8288

# Terminal 4 — Dagster asset UI
dagster dev -m data_platform.dagster_defs
# → http://localhost:3000
```

Turn tracing on before an intelligence run so Phoenix receives spans:

```bash
export AGENTIC_OTEL_ENABLED=true
export AGENTIC_OTEL_ENDPOINT=http://localhost:6006/v1/traces
python -m agentic_layer.scripts.run_local_flow \
  --canonical output/canonical/ice-annual-fy2024.v1.canonical.json
```

| Service | URL | Purpose |
| --- | --- | --- |
| API + Inngest endpoint | http://localhost:8000 | review API, `/api/inngest`, `/health` |
| Inngest dev UI | http://localhost:8288 | runs, steps, waits, retries |
| Phoenix | http://localhost:6006 | LLM/tool/agent traces (`document.agentic_pipeline`) |
| Dagster | http://localhost:3000 | `canonical_pdf_document`, `agentic_handoff`, job `document_pipeline` |
| PostgreSQL | localhost:5432 or 5433 | runs, results, reviews, checkpoints |

In Dagster, materialize job `document_pipeline` (defaults to `examples/sample_report.pdf`).
That writes the canonical JSON and emits `document.canonicalized`, which Inngest picks up
if the dev server is running.

To use a real model, set `AGENTIC_LLM_PROVIDER=openai` and `OPENAI_API_KEY`. Every model
response is still validated against a Pydantic schema, and a schema failure triggers one
in-node repair attempt before the node degrades to a review-forcing fallback.

---

## 6. Repository layout

```text
src/agentic_layer/
├── config.py                # settings + thresholds
├── versions.py              # pipeline/graph/agent/prompt/policy versions
├── events/                  # typed event contracts, keys, publishers
├── dagster_handoff/         # document.canonicalized emitter + Dagster asset
├── schemas/                 # AgenticResult, LLM drafts, review contracts
├── llm/                     # model interface, stub model, prompts
├── tools/                   # the closed set of agent capabilities
├── policy/                  # deterministic review + compliance policy
├── graph/                   # state, deps, nodes, routing, builder, runner
├── persistence/             # PostgreSQL models + idempotent repositories
├── workflow/                # workflow service, steps, downstream, container
├── inngest_app/             # Inngest client + function bindings
├── api/                     # FastAPI app + review API
├── observability/           # OpenTelemetry / Phoenix tracing
├── evaluation/              # dataset + scoring harness
└── scripts/                 # init_db, run_local_flow
```

Tests live in `tests/agentic_layer/`.

---

## 7. Tools the agents may call

Agents never get SQL, shell access or generic HTTP. They get narrow, typed tools that run
under a `ToolContext` carrying tenant, identity and permissions, with enforced timeouts,
validated inputs/outputs and audit logging:

```text
get_document_pages     get_document_section   search_taxonomy      lookup_policy
resolve_company        resolve_supplier       lookup_geography
semantic_search        get_related_documents  pii_scan
```

Swap the reference implementations (in-memory taxonomy, master data and bag-of-words
index) for your real catalog, MDM and vector database without touching any node.

---

## 8. Persistence

| Table | Contents |
| --- | --- |
| `document_processing_runs` | one row per idempotency key, status, attempt, lineage |
| `agent_results` | the full `AgenticResult`, tokens, cost, latency, versions |
| `review_tasks` | reviewer-facing snapshot, decision, edits |
| `approved_document_intelligence` | final record with all metadata layers |
| `emitted_events` | outbox guaranteeing at-most-once event emission |

Every row is stamped with `pipeline_version`, `graph_version`, `agent_version`,
`prompt_version`, `policy_version`, `taxonomy_version`, `schema_version`, `model_name`
and `input_hash`. All writes are idempotent.

---

## 9. Observability

`observability/tracing.py` wires OpenTelemetry to Phoenix (`AGENTIC_OTEL_ENABLED=true`).
Spans mirror the graph:

```text
document.agentic_pipeline
├── load_context
├── classification → llm.call, taxonomy.search
├── metadata       → llm.call, entity.resolve
├── quality        → llm.call
├── compliance     → pii.scan, llm.call
├── enrichment     → vector.search, llm.call
└── finalize
```

Attributes carry ids, versions, token counts, latency, cost, confidence and risk score.
Attribute names that look like content (`text`, `excerpt`, `sample`, `secret`, …) are
filtered out, so unredacted PII cannot reach telemetry.

---

## 10. Events

```text
document.canonicalized       document.agentic.completed
document.review.requested    document.review.completed
document.reprocess.requested document.approved
document.rejected            document.indexing.requested
                             document.catalog_sync.requested
```

All are Pydantic models with `extra="forbid"`, and all carry ids and URIs rather than
document payloads.

---

## 11. Testing and evaluation

```bash
pytest                    # unit + integration, fully offline
pytest tests/agentic_layer/test_workflow.py -v
python -m agentic_layer.evaluation.run_eval
```

The suite covers each node, every routing decision, tool contracts (permissions, input
validation, timeouts, redaction), full graph runs, workflow paths (auto-approve, review
and resume, rejection, reprocessing, timeout), idempotency and the review API.

The evaluation harness scores a labelled dataset on classification accuracy, PII
precision/recall, quality-recommendation accuracy, auto-approval and false auto-approval
rate, latency and cost per document. Add your own labelled cases to
`src/agentic_layer/evaluation/dataset.jsonl`.

---

## 12. Configuration reference

Everything is environment driven with the `AGENTIC_` prefix (see `.env.example`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGENTIC_ENVIRONMENT` | `local` | `production` refuses to start with development settings (see the README) |
| `AGENTIC_REVIEW_API_REQUESTS_PER_MINUTE` | `120` | limit per reviewer and API process |
| `AGENTIC_DATABASE_URL` | `postgresql+asyncpg://agentic:agentic@localhost:5432/agentic` | application database |
| `AGENTIC_CHECKPOINT_DATABASE_URL` | same database, `psycopg` driver | LangGraph checkpoints (empty = in-memory) |
| `AGENTIC_TEST_DATABASE_URL` | `…/agentic_test` | database pytest truncates between tests |
| `AGENTIC_LLM_PROVIDER` | `stub` | `stub` or `openai` |
| `AGENTIC_EMBEDDING_PROVIDER` | `hash` | `hash` (offline) or `openai` (sends document text to OpenAI) |
| `AGENTIC_SEARCH_MIN_SCORE` | `0.1` | search hits at or below this similarity are dropped |
| `AGENTIC_DOCUMENT_ROOT` | `output` | root for resolving relative canonical URIs |
| `AGENTIC_CLASSIFICATION_CONFIDENCE_THRESHOLD` | `0.75` | below this → review |
| `AGENTIC_QUALITY_SCORE_THRESHOLD` | `0.70` | below this → review |
| `AGENTIC_COMPLIANCE_RISK_THRESHOLD` | `0.50` | at or above → review |
| `AGENTIC_AUTO_APPROVE_RISK_THRESHOLD` | `0.35` | above this → review |
| `AGENTIC_MAX_CLASSIFICATION_RETRIES` | `1` | semantic retries in the graph |
| `AGENTIC_MAX_METADATA_ATTEMPTS` | `2` | metadata attempts before review |
| `AGENTIC_OTEL_ENABLED` | `false` | send traces to Phoenix |

---

## 13. Where to extend it next

- Replace the in-memory taxonomy and master data with catalog/MDM lookups.
- Add a Phoenix evaluation job that scores production traces on a schedule.
- Parallelize `quality` and `compliance` (they are independent).
- Route cheap documents to a smaller model based on `deterministic_quality_score`.

Keep the invariant intact when you do: **Dagster owns deterministic data processing,
Inngest owns distributed and business workflow, LangGraph owns bounded AI reasoning.**
