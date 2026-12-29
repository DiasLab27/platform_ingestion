# ADR-001: Platform-Neutral Data & AI Ingestion and Intelligence Architecture

**Status:** ACCEPTED  
**Version:** 1.2  
**Architecture style:** Layered, event-driven, ports-and-adapters, asset-oriented deterministic data plane + event-driven agentic plane  
**Primary audience:** Data engineers, AI engineers, platform engineers, architects, governance teams

> **Implementation note:** the current code implements the specialist agents with LangGraph
> rather than Pydantic AI. PySpark and Terraform are not implemented yet.

## Executive decision

The platform separates **deterministic data engineering** from **agentic intelligence**. Source retrieval, security checks, parsing, OCR, PySpark transformation, deterministic quality rules and Delta Lake persistence remain conventional, repeatable software. **Dagster** is introduced as the deterministic data control plane for schedules, sensors, asset orchestration, partitions and backfills. **Async Python** is used selectively at I/O boundaries, not as a replacement for PySpark or CPU/GPU parallelism. **OpenMetadata** is the governance plane for catalog, ownership, lineage, glossary and impact analysis.

After canonicalization, the platform emits `document.canonicalized`. **Inngest** then owns durable agentic workflows and human-in-the-loop control. **Pydantic AI** implements specialist agents with typed outputs. **Arize Phoenix**, via OpenTelemetry/OpenInference, observes AI calls and evaluations. **Terraform** provisions the runtime and remains outside domain logic.

> **Operating principle:** Dagster tells the deterministic data plane *what data work should run and be materialized*; Inngest tells the agentic plane *what reasoning workflow should run and resume*; Phoenix tells engineers *what happened inside AI operations*; OpenMetadata tells the organization *what the data asset is, who owns it, and where it came from*.

## 1. Context and problem statement

The platform must process structured and unstructured enterprise data while remaining cloud-agnostic and operationally governable. The earlier architecture already separated deterministic ingestion from agentic reasoning. The new requirements add three capabilities that materially strengthen the deterministic side:

- **Dagster** for event/sensor triggers, schedules, partitions, asset checks and historical backfills.
- **Asynchronous programming** for bounded concurrency on I/O-heavy operations such as object-store retrieval, HTTP calls and metadata APIs.
- **OpenMetadata** for enterprise cataloging, ownership, lineage, glossary, classification and impact analysis.

These additions must not create overlapping orchestration engines or move deterministic work into AI agents.

## 2. Architecture blueprint

![ADR-001 v1.2 integrated architecture](0001-architecture.png)

**Figure 1 - Integrated target architecture.** The diagram is the visual reference for this ADR. Dagster owns deterministic data orchestration (schedules, sensors, assets, partitions, backfills and asset checks); the deterministic engine performs retrieval, parsing/OCR, PySpark normalization, validation and Delta persistence; `document.canonicalized` is the explicit hand-off into the Inngest-orchestrated agentic intelligence layer; OpenMetadata provides cross-cutting catalog, lineage and governance; Phoenix observes AI behavior through OpenTelemetry/OpenInference; and Terraform remains the infrastructure-as-code foundation.

The arrows are intentional: black arrows represent primary data flow, purple dashed arrows represent events/workflow transitions, red dashed arrows represent telemetry, and teal dashed arrows represent governance/metadata synchronization.

### Architectural planes

| Plane | Standard | Responsibility |
|---|---|---|
| Source & adapter plane | fsspec, PySpark JDBC, Structured Streaming, FastAPI/webhooks | Provider-neutral acquisition and ingress |
| Deterministic data control plane | **Dagster** | Schedules, sensors, assets, partitions, backfills, run coordination |
| Deterministic execution plane | Docling, PyMuPDF, PaddleOCR/Tesseract, openpyxl, **PySpark** | Parsing, OCR, normalization, transformation and deterministic validation |
| Canonical storage plane | **Delta Lake / Parquet** | Transactional canonical state, raw/canonical/quarantine zones |
| Governance plane | **OpenMetadata** | Catalog, ownership, domains, glossary, classifications, lineage and impact analysis |
| Agentic control plane | **Inngest** | Durable AI workflow state, retries, branching, waits and HITL |
| Agent implementation | **Pydantic AI** / agent SDKs | Specialist reasoning and typed outputs |
| AI observability plane | **Phoenix + OTel/OpenInference** | Agent/model/tool/retrieval traces, tokens, latency and evaluations |
| Infrastructure plane | **Terraform** | Environment provisioning and cloud/on-prem deployment |

## 3. Why Dagster is worth adding

Dagster is valuable because the deterministic side is naturally **asset-oriented**. A raw landing object, canonical Delta table, quarantine table and analytics Parquet dataset are data assets with dependencies and partitions. Dagster should orchestrate these assets rather than individual Kafka records.

### Use Dagster for

- Scheduled batch ingestion and source polling.
- Sensors that react to new files, manifests or external state.
- Daily/hourly/source/tenant partitions.
- Selective backfills when logic or contracts change.
- Asset dependency visualization and materialization history.
- Coordinating Spark jobs and deterministic document batches.
- Data checks that determine whether an asset is publishable.

### Do not use Dagster for

- Per-record Kafka stream processing; Spark Structured Streaming owns that execution.
- LLM reasoning loops or long human approval waits; Inngest owns those workflows.
- AI trace inspection; Phoenix owns that concern.

**Processing benefit:** Dagster does not make Spark transformations intrinsically faster. It improves **effective throughput and recoverability** by avoiding unnecessary recomputation, targeting only missing/failed partitions, parallelizing independent assets, and making backfills explicit and observable.

## 4. Async programming protocol

Async Python is a **selective I/O concurrency technique**, not a platform-wide execution engine.

### Good async candidates

- Concurrent `fsspec`/object-store retrieval where the adapter supports asynchronous operations.
- REST/API and webhook interactions.
- OpenMetadata API publication.
- Concurrent metadata lookups.
- Bounded calls to remote OCR or security services.

### Keep these out of the asyncio event loop

- PySpark transformations: execute in Spark executors.
- Docling/OCR CPU/GPU inference: use worker processes, dedicated services or accelerators.
- PDF rendering/image preprocessing: process pool or specialized worker.

Use bounded concurrency, timeouts, cancellation, connection pooling and backpressure. Never launch unbounded `asyncio.gather()` across a large corpus.

## 5. Deterministic ingestion flow

```text
Source arrival / schedule
        |
        v
Dagster sensor / schedule / asset partition
        |
        v
Source adapter
        |
        +--> async I/O for retrieval / remote calls
        |
        v
Security + SHA-256 + media validation
        |
        v
Parser / reader router
  +-----+---------------------+
  |                           |
 PDF / scan                Tabular
  |                           |
Docling -> PyMuPDF          PySpark readers
  |                           |
OCR if required             Spark transforms
  +------------+--------------+
               v
Deterministic quality rules
               |
        +------+------+
        |             |
      valid        rejected
        |             |
        v             v
 Delta canonical   Delta quarantine
        |
        +--> OpenMetadata asset/lineage update
        |
        v
 document.canonicalized
```

## 6. Dagster partition and backfill model

Partition by a dimension that represents a reproducible unit of data work, for example `ingestion_date`, `source_system`, `tenant`, or a composite partition. Backfills should re-materialize only affected partitions.

Example:

```text
canonical_transactions
  2026-08-01  OK
  2026-08-02  FAILED  <- backfill
  2026-08-03  FAILED  <- backfill
  2026-08-04  FAILED  <- backfill
  2026-08-05  OK
```

For high-volume document ingestion, prefer a batch/manifest partition rather than one Dagster run per tiny file. For Kafka, Spark Structured Streaming processes records continuously while Dagster supervises deployment, configuration, health and batch-derived assets.

## 7. OpenMetadata governance model

OpenMetadata is **not** the operational state store and should not receive every document-row event. It stores enterprise-level metadata about assets and pipelines.

| Runtime/canonical metadata | OpenMetadata governance metadata |
|---|---|
| `document_id`, `ingestion_id`, checksum | Dataset/table identity and description |
| parser used, quality status | Owner, domain, glossary terms |
| source URI, contract version | Source-to-target lineage |
| processing timestamps | Classification/tags and governance policy |
| row/document-level diagnostics | Pipeline relationships and impact analysis |

Recommended lineage:

```text
Source system
   -> Dagster asset / Spark job
   -> Delta raw
   -> Delta canonical
   -> Analytics Parquet / API / RAG index
```

OpenMetadata receives **summarized asset and pipeline lineage**, while detailed run and record diagnostics remain in Delta/operational stores.

## 8. Canonical data and storage

Canonical models remain the stable hand-off contract:

- `CanonicalDocument` - normalized unstructured content and blocks.
- `CanonicalDataset` - normalized structured/tabular data.
- `CanonicalMetadata` - source, lineage, schema/contract and processing metadata.
- `QualityReport` - deterministic quality outcomes and diagnostics.

Delta Lake remains the transactional table layer; Parquet is the physical analytical format. Raw, canonical and quarantine zones remain logically separate.

## 9. Event boundary: deterministic to agentic

Only after deterministic processing succeeds does the platform emit `document.canonicalized` (or an equivalent dataset event). The payload should contain references and correlation identifiers rather than the entire sensitive document.

```json
{
  "event": "document.canonicalized",
  "document_id": "doc-123",
  "ingestion_id": "ing-456",
  "canonical_uri": "logical://canonical/doc-123",
  "contract_version": "1.2.0",
  "correlation_id": "corr-789"
}
```

## 10. Agentic intelligence: Inngest + Pydantic AI

Inngest owns the **durable workflow lifecycle** after canonicalization. Pydantic AI implements specialist agents and typed outputs.

Typical flow:

```text
document.canonicalized
        |
        v
      Inngest
        |
        +--> Classification Agent (Pydantic AI)
        +--> Metadata Agent
        +--> Quality Agent
        +--> Compliance/PII Agent
        +--> Enrichment Agent
        |
        +--> confidence/policy gate
                 |
          +------+------+
          |             |
        low           acceptable
          |             |
   wait for human       |
          +-------------+
                 |
                 v
             publish
```

AI output is stored separately until a governed promotion rule explicitly updates canonical state.

## 11. Observability: Phoenix + OpenTelemetry/OpenInference

Phoenix is cross-cutting AI observability, not workflow orchestration. Capture model calls, agent spans, tools, retrievals, latency, token usage and evaluation results. Correlate Phoenix spans with Inngest and deterministic runs using identifiers such as:

- `document_id`
- `ingestion_id`
- `dagster_run_id`
- `inngest_run_id`
- `correlation_id`
- `agent_name`
- OTel `trace_id`

Sensitive content should be redacted or omitted from telemetry by default.

## 12. Dagster vs Inngest vs Phoenix vs OpenMetadata

| Question | System |
|---|---|
| What deterministic data asset should run/materialize/backfill? | **Dagster** |
| What happened to the durable agentic workflow? | **Inngest** |
| What happened inside the AI/model/tool execution? | **Phoenix** |
| What is this data asset, who owns it, and what is its lineage? | **OpenMetadata** |
| Where is canonical transactional state? | **Delta Lake** |
| Who performs distributed tabular compute? | **PySpark** |

This boundary is mandatory to prevent orchestration overlap.

## 13. Infrastructure and Terraform

Terraform remains the infrastructure plane and provisions cloud/on-prem modules for object storage, compute, Spark, Kafka, Dagster, OpenMetadata, Phoenix, databases, networking, IAM and secrets integration. Provider-specific details remain in infrastructure modules and adapters, not domain/application logic.

## 14. Mandatory implementation guardrails

1. Deterministic engineering tasks must not become agentic without a semantic reason.
2. Dagster owns deterministic data orchestration; Inngest owns agentic workflow state.
3. Spark Structured Streaming owns line-rate Kafka processing; Dagster does not schedule each record.
4. Async is used only for bounded I/O concurrency; CPU/GPU work uses appropriate workers/executors.
5. Canonicalize and deterministically validate before semantic agents run.
6. Pydantic v2 validates bounded Python boundaries, not billions of Spark rows.
7. Pydantic AI outputs are typed, auditable and governed before promotion.
8. OpenMetadata stores governance/catalog/lineage metadata, not per-record operational state.
9. Delta Lake remains the canonical transactional table layer.
10. RAG remains downstream of canonical publication.
11. Correlation IDs propagate across Dagster, Delta, Inngest, Phoenix and OpenMetadata.
12. Terraform/provider-specific infrastructure concerns remain outside domain logic.

## 15. Consequences

### Benefits

- Reliable historical reprocessing through Dagster partitions/backfills.
- Faster I/O-heavy ingestion through bounded async concurrency.
- Clear asset ownership and lineage through OpenMetadata.
- Scalable compute remains in PySpark rather than Python object loops.
- Agentic reasoning remains isolated from deterministic ingestion.
- Durable HITL/retry behavior through Inngest.
- AI-specific diagnosis and evaluation through Phoenix.
- Cloud portability is preserved through adapters, open formats and Terraform modules.

### Trade-offs

- More control-plane components to operate and secure.
- Dagster and Inngest boundaries require governance to avoid duplicated orchestration.
- OpenMetadata introduces metadata integration and synchronization work.
- Async code increases complexity if used outside clear I/O boundaries.
- Cross-system correlation and event schemas become first-class contracts.

## 16. Implementation phases

| Phase | Focus | Exit criterion |
|---|---|---|
| 1 | Canonical contracts + deterministic PDF MVP | Repeatable canonical output; parser/OCR fallback and quarantine tests pass |
| 2 | Delta + Dagster asset model | Idempotent Delta state; partitions, sensors and a selective backfill demonstrated |
| 3 | Async I/O + PySpark scale hardening | Bounded concurrency proven for I/O; Spark load/recovery tests meet target |
| 4 | OpenMetadata governance | Canonical assets have owner/domain/schema and source-to-serving lineage |
| 5 | Inngest + Pydantic AI | One typed specialist agent, retry policy and HITL resume path work end-to-end |
| 6 | Phoenix + publication | Cross-plane correlation works; eval baseline exists; API/analytics/RAG publication is operational |

## 17. Recommended repository boundaries

```text
src/
├── domain/                 # canonical models, policies, neutral contracts
├── application/            # deterministic use cases and ports
├── adapters/
│   ├── storage/            # fsspec/cloud-specific implementations
│   ├── parsers/            # Docling, PyMuPDF
│   ├── ocr/                # PaddleOCR, Tesseract
│   ├── spark/              # PySpark readers/transforms/Delta writes
│   ├── governance/         # OpenMetadata adapter
│   └── events/             # event publication
├── orchestration/
│   ├── dagster/            # assets, jobs, sensors, schedules, partitions/backfills
│   └── inngest/            # agentic workflows only
├── agents/                 # Pydantic AI specialist agents and typed outputs
├── observability/          # OTel/OpenInference/Phoenix instrumentation
├── api/                    # FastAPI ingress/serving
└── config/
infra/
└── terraform/
```

## 18. Final decision

Adopt **Dagster, selective async I/O and OpenMetadata** as complementary additions to the deterministic ingestion architecture. They are worthwhile because they address three gaps without changing the core technology standards: Dagster adds asset-aware scheduling and backfills; async improves I/O utilization; OpenMetadata adds enterprise governance and lineage. Keep **PySpark** as the scale-out compute engine, **Delta Lake** as canonical transactional storage, **Inngest + Pydantic AI** as the agentic control/intelligence layer, **Phoenix** as AI observability, and **Terraform** as infrastructure provisioning.
