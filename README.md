# Agentic Document Platform

Turns a PDF into an approved, queryable intelligence record in PostgreSQL.

![Target architecture](docs/adr/0001-architecture.png)

The diagram shows the *target* architecture. See [Production status](#production-status)
for what is implemented today.

| Package | Role |
|---|---|
| [`pdf_ingestion`](src/pdf_ingestion) | Deterministic: PDF → `CanonicalDocument` JSON, Markdown, table CSVs, cropped images. Never calls an LLM. |
| [`agentic_layer`](src/agentic_layer) | Reads the canonical JSON: classification, metadata, quality, PII scan, enrichment, review policy, persistence. |
| [`data_platform`](src/data_platform) | Runs both as one pipeline (CLI and Dagster). |

Two rules hold throughout: the same PDF always goes through the same non-AI parsing, and
**the model proposes while deterministic policy decides** what is approved.

## Quick start

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and PostgreSQL with
[pgvector](https://github.com/pgvector/pgvector) 0.8+. No API key is needed: the default model
provider is an offline stub.

```bash
uv sync --extra parsers --extra ocr --extra inngest --extra dev
cp .env.example .env

./scripts/pg.sh start        # user-owned PostgreSQL on port 5433, no sudo
uv run platform-initdb
uv run platform-run          # processes examples/sample_report.pdf
```

`pg.sh` expects PostgreSQL 17 binaries and pgvector (`postgresql-17-pgvector` on Debian and
Ubuntu, from the [PostgreSQL repository](https://wiki.postgresql.org/wiki/Apt)); set `PGBIN` for another location, or point the URLs
in `.env` at an existing server. The first run also downloads the Docling models.

Process your own document:

```bash
uv run platform-run --pdf path/to/file.pdf --document-id my-document
```

## Commands

| Command | Purpose |
|---|---|
| `platform-run` | Full pipeline, PDF to PostgreSQL |
| `platform-initdb` | Create or upgrade the database schema |
| `pdf-ingest` | Ingestion only |
| `platform-ingest` | Ingest every PDF in `<AGENTIC_DOCUMENT_ROOT>/incoming/<tenant>/` and send it to Inngest; for unattended jobs |
| `agentic-demo` | Intelligence layer only, on the sample canonical document |
| `agentic-eval` | Score the labelled evaluation dataset |
| `agentic-create-key` | Generate a reviewer key for the review API |
| `agentic-reindex` | Rebuild the search index from the approved documents |
| `platform-inngest-send` | Send an ingested document to Inngest |

Services: `uv run uvicorn agentic_layer.api.server:app --port 8000` (review and search
APIs, Inngest endpoint) and `uv run dagster dev -m data_platform.dagster_defs` (needs `--extra dagster`).

## Containers

```bash
docker compose up --build        # API :8000, Inngest :8288, PostgreSQL, S3 storage :8333
docker compose --profile pipeline run --rm pipeline   # ingest the sample PDF
```

One [Dockerfile](Dockerfile) builds two images, both running as a non-root user:

| Target | Contents |
|---|---|
| `api` | Review and search APIs, Inngest endpoint, `platform-initdb` |
| `pipeline` | PDF parsers, `platform-run`, Dagster. About 3 GB (1.3 GB to download): PyTorch without GPU support, and the parser models, so it needs no downloads at runtime |

The images default to `AGENTIC_ENVIRONMENT=production`, so they refuse to start until they are
[configured for it](#production-mode); Compose sets `local`.

CI publishes both tested images, `ghcr.io/diaslab27/platform_ingestion/api` and `.../pipeline`: every merge to
`main` as the commit SHA and `latest`, and every Git tag such as `v1.2.0` as `1.2.0`. Deploy a
version or, better, the digest shown in the workflow summary, not `latest`. CI fails when an
image has a high or critical vulnerability with a fix available; `uv lock --upgrade-package <name>`
or a rebuild usually resolves it. Exceptions, with their reasons, are in [.grype.yaml](.grype.yaml).

Compose reads `OPENAI_API_KEY`, `AGENTIC_LLM_PROVIDER` and `AGENTIC_REVIEW_API_KEYS` from
`.env`. It is a **local** stack with fixed credentials and an unsigned Inngest dev server. To
deploy to Azure, follow [infra/azure](infra/azure/README.md). Elsewhere, use a managed PostgreSQL and bucket, inject secrets from your platform, and
run `platform-initdb` as a one-off job before each release. `./scripts/container-smoke.sh` tests the API image end to end.

## Layout

```text
src/            pdf_ingestion, agentic_layer, data_platform
tests/          one folder per package
config/         ingestion settings (YAML)
examples/       synthetic PDF, sample canonical JSON, Python usage
scripts/pg.sh   local PostgreSQL helper
infra/azure/    Azure deployment (Bicep) and guide
docs/           architecture, guides and decision records
```

## Configuration

- Intelligence layer: `AGENTIC_*` variables, documented in [.env.example](.env.example)
- Ingestion: [config/ingestion.yaml](config/ingestion.yaml); `PDF_INGEST_*` variables override
  it, and `--output-dir` overrides both

Never commit `.env` or real documents. `.gitignore` blocks both, except the synthetic sample.

## Document storage and malware scanning

Results go to a directory or, with the `cloud` extra, to object storage. Give both layers the
same root:

```bash
uv sync --extra parsers --extra inngest --extra cloud
export AGENTIC_DOCUMENT_ROOT=s3://my-bucket/platform
uv run platform-run --pdf s3://my-bucket/incoming/report.pdf --output-dir s3://my-bucket/platform
```

Credentials come from the provider's usual variables or the machine's role. `AWS_ENDPOINT_URL`
selects another S3-compatible service, and `AZURE_STORAGE_ACCOUNT_NAME` the Azure account.
`s3://` and `abfs://` (Azure Blob Storage) are tested against local emulators; `gs://` uses the
same code but is not.

Each accepted result is a new `canonical/<document_id>.v<N>.canonical.json` that is never
overwritten; Markdown, tables and images hold the latest version only. Sending an unchanged PDF
again returns the stored result, also after a restart; `--force-reprocess` parses it again.
Document IDs are not separated by tenant, so give each tenant its own root.

To scan every PDF with ClamAV before it is parsed, set:

```bash
export PDF_INGEST_MALWARE_SCANNER=clamd PDF_INGEST_CLAMD_HOST=clamav.internal
```

Infected files are rejected with `MALWARE_DETECTED`. If the scanner cannot be reached, the
document fails and is not parsed. Run clamd with `AlertExceedsMax yes`, as
[compose.yaml](compose.yaml) does: otherwise it reports files above its limits as clean. Keep it
on a private network, because its protocol has no encryption or authentication.

## Review API access

Every `/api/reviews` route needs a reviewer key. Each key fixes the reviewer's identity and
tenant, so neither can be set in a request. Create one per reviewer and tenant:

```bash
uv run agentic-create-key --reviewer-id jane.doe --tenant-id acme
```

Add the printed entry to `AGENTIC_REVIEW_API_KEYS` (format in [.env.example](.env.example)),
restart the API, and call it with `Authorization: Bearer <key>`. Remove the entry to revoke
the key. Serve the API over HTTPS outside local development.

Keys expire after 90 days, or after `--expires-in-days`. The API logs a warning at startup when a
key expires within 14 days. Entries without `expires_at` never expire and are refused in production.

Each reviewer may send `AGENTIC_REVIEW_API_REQUESTS_PER_MINUTE` requests (default 120), then gets
`429` with `Retry-After`. Each API process counts separately. Requests without a valid key are
refused before any database work and are not counted: limit those per address at your proxy.

## Production mode

With `AGENTIC_ENVIRONMENT=production`, the API lists every unsafe setting and refuses to start:

| Setting | Requirement |
|---|---|
| `AGENTIC_DATABASE_URL`, `AGENTIC_CHECKPOINT_DATABASE_URL` | Both set; passwords of 12+ characters that differ from the user name |
| `AGENTIC_INNGEST_DEV` | `false`, and `INNGEST_DEV` unset, so unsigned requests are refused |
| `AGENTIC_INNGEST_BASE_URL` | `https://` event endpoint, `https://inn.gs` for Inngest Cloud |
| `AGENTIC_INNGEST_EVENT_KEY`, `AGENTIC_INNGEST_SIGNING_KEY` | Set |
| `AGENTIC_LLM_PROVIDER` | Not `stub`; `openai` also needs `OPENAI_API_KEY` |
| `AGENTIC_DOCUMENT_ROOT` | Absolute path or storage URI |
| `AGENTIC_REVIEW_API_KEYS` | At least one entry, all with `expires_at` |

It also turns off `/docs` and the OpenAPI schema, and `/health` returns only the status. Dagster
runs and `platform-ingest` check the application database, Inngest URL and event key, and require
`PDF_INGEST_MALWARE_SCANNER=clamd`. `platform-run` and `agentic-demo` refuse to run, because they
simulate the reviewer's decision. `pdf-ingest` has no such check.

Inngest must sign its requests, including registration: register the app from the Inngest
dashboard, not with an unsigned `curl -X PUT`. For a self-hosted Inngest server, also set
`INNGEST_API_BASE_URL` to its address.

## Search

Once a document is approved, its text is split into passages and indexed in PostgreSQL with
pgvector. Agents use the index to find related documents, and reviewers can query it with
their API key. Results only ever come from the key's tenant:

```bash
curl -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"query": "travel reimbursement", "limit": 5}' http://localhost:8000/api/search
```

Each hit gives the document, page, similarity score and a snippet. Only the latest approved
version is searchable.

- **Embeddings:** the default, `hash`, works offline but matches words rather than meaning.
  `AGENTIC_EMBEDDING_PROVIDER=openai` matches meaning, but **sends the text of every approved
  document, and every search query, to OpenAI**.
- **Masking:** emails, phone numbers, card numbers and secrets that match the scanner's patterns
  are masked in indexed text before it is stored or sent. Names and unusual formats can get
  through, and search queries are not masked.
- **Reindexing:** run `agentic-reindex` after changing the embedding model, and once to index
  documents approved before search existed.

## Database migrations

`platform-initdb` applies pending [Alembic](https://alembic.sqlalchemy.org) migrations. Run it
on install and **before starting each new release**; services refuse to start on any other
schema version. Back up production databases first. A database created before migrations
existed is adopted with its data if its tables match, and left unchanged otherwise.

Enabling pgvector needs a superuser. If the application role is not one, an administrator must
run `CREATE EXTENSION vector;` in the database first.

After changing `persistence/models.py`, generate a migration against an up-to-date
development database, then review the file:

```bash
uv run platform-initdb
uv run alembic revision --autogenerate --rev-id 0003 -m "describe the change"
```

A test fails if the models and migrations disagree. LangGraph manages its own `checkpoint*`
tables.

## Development

```bash
uv run ruff check .
uv run pytest
```

Tests need PostgreSQL and **truncate every table** in the database named by
`AGENTIC_TEST_DATABASE_URL`. Use a throwaway database. The S3, Azure and ClamAV tests are skipped
unless `PDF_INGEST_TEST_S3_ROOT`, `PDF_INGEST_TEST_AZURE_ROOT` and `PDF_INGEST_TEST_CLAMD_PORT` are set, as in
[CI](.github/workflows/ci.yml).

## Production status

The pipeline runs end to end locally. These gaps must be closed before a production deployment:

| Area | Today | Needed |
|---|---|---|
| Review API | Bearer keys with expiry, one reviewer and tenant each; per-process rate limit | TLS, per-address limits at the proxy, single sign-on if required |
| Inngest endpoint | Signed requests enforced in [production mode](#production-mode) | An Inngest Cloud account or self-hosted server |
| Downstream consumers | Search index in PostgreSQL; catalog, Delta and notification handlers only write to memory | Real integrations |
| Malware scan | ClamAV adapter, off by default, required for ingestion in production mode; the Azure job runs its own | A managed ClamAV service for Dagster |
| Document storage | Local disk, S3 or Azure Blob Storage; tenants need separate roots | A bucket with encryption, versioning, backups and least-privilege access |
| Knowledge tools | In-memory taxonomy and master data | Real sources |
| Deployment | Images published to GitHub's registry; Azure templates for the API and a PDF ingestion job, not yet tried on a real subscription | A first deployment |

## Documentation

- [Ingestion architecture](docs/architecture.md)
- [Intelligence layer reference](docs/agentic-layer.md)
- [End-to-end walkthrough](docs/guides/end-to-end.md)
- [ADR 0001: ingestion and intelligence architecture](docs/adr/0001-ingestion-and-intelligence-architecture.md)
