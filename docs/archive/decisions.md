# Architecture Decision Records

**Project**: Retail Data Analysis Agent
**Last Updated**: 2026-11-26

This file is append-only. Superseded decisions are marked `Superseded by ADR-NNN` and kept for historical context. New decisions are added at the bottom.

---

## ADR-001: MockBigQueryClient via Dependency Injection

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: The BigQuery client is an abstract base class (`BigQueryClient`) with two concrete implementations: `MockBigQueryClient` (active in v1) and `RealBigQueryClient` (stub in v1). The active implementation is passed into `build_graph()` as a constructor argument. No conditional imports, no environment-variable branching inside business logic.

**Reason**: The swap from mock to real must be mechanical — a single line change at the composition root — with zero modifications to nodes, tools, or validators. Conditional imports (`if settings.use_mock: ...`) scatter the decision across files and make testing harder because you cannot independently test the graph with a custom client. Dependency injection keeps the graph nodes unaware of which client they have; they call `bq_client.run_query(sql)` regardless.

**Alternatives considered**:
- **Conditional imports with an env flag** (`USE_MOCK_BQ=true`): Rejected. This couples business logic to environment configuration and makes it impossible to run both clients in the same process (e.g., for integration tests that compare mock vs. real output).
- **Monkey-patching in tests**: Rejected. Brittle; depends on import order; harder to reason about in a multi-module system.
- **Feature flag in `settings.py`**: Same problem as conditional imports — the branch lives inside a node function rather than at the boundary.

**Consequences**:
- `app/agent/graph.py` exports `build_graph(bq_client: BigQueryClient) -> CompiledGraph`. All callers must supply a client.
- `app/cli.py` owns the decision: `build_graph(bq_client=MockBigQueryClient())` in v1. Changing to real BigQuery requires updating one line in `cli.py` only.
- Tests instantiate `build_graph(bq_client=MockBigQueryClient(fixture="orders_fixture"))` directly — no environment variables required to run the test suite.
- `RealBigQueryClient` must pass the same ABC contract as `MockBigQueryClient`; any divergence is a type error caught at construction time.

---

## ADR-002: ChromaDB Embedded (No Server) vs. Qdrant

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: Use ChromaDB in embedded mode (`chromadb.PersistentClient(path=settings.chroma_persist_dir)`). No separate vector database server is required. Data persists to `data/chroma/` on the local filesystem.

**Reason**: This is a single-user CLI tool for v1. The Golden Bucket will contain 10–15 seeded trios plus auto-saved successful queries. At this scale, embedded ChromaDB with cosine similarity is more than sufficient; query latency is under 10ms. Running a separate Qdrant (or Weaviate, Pinecone) server introduces ops overhead, a network dependency, and a failure mode (server down) for a local CLI that should work offline. Portability — the ability to `git clone` + `pip install` + run — is a first-class requirement for executive demos.

**Alternatives considered**:
- **Qdrant (server mode)**: Superior at scale (millions of vectors, hybrid search, filtering). Overkill for <1,000 documents. Requires Docker or a cloud account. Rejected for v1.
- **Qdrant (in-memory Python client)**: Available but less mature than ChromaDB embedded. ChromaDB has better Python ecosystem integration and is the de-facto standard for LangChain RAG examples, reducing onboarding friction.
- **pgvector (PostgreSQL extension)**: Would require PostgreSQL, which conflicts with the SQLite decision (ADR-003). Two databases for a CLI tool is not justified.
- **FAISS (Meta)**: No built-in persistence or metadata filtering. Would require custom serialization. ChromaDB wraps FAISS internally for some configurations while adding the persistence and metadata layers we need.

**Consequences**:
- `data/chroma/` must be gitignored (it is).
- ChromaDB schema migrations are managed by recreating the collection (the seed script is idempotent via upsert semantics).
- Upgrading to Qdrant server in a future multi-user API version requires replacing `app/rag/retriever.py` only; the tool contract (`query_golden_bucket`, `upsert_golden_bucket`) remains unchanged.
- Similarity metric: cosine distance (ChromaDB default for embedding functions). Threshold: `distance <= 0.10` (equivalent to cosine similarity >= 0.90).

---

## ADR-003: SQLite vs. PostgreSQL for Report Persistence

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: Use SQLite (via SQLAlchemy ORM) for `saved_reports` and `user_preferences`. Database file at `data/retail_agent.db`. Use SQLAlchemy (not raw `sqlite3`) for ORM, type safety, and future migration support.

**Reason**: This is a single-user local CLI. SQLite requires no server, no credentials, no connection pool tuning, and produces a single portable file that can be backed up with `cp`. It ships with Python's standard library. For the two small tables in scope (saved reports, user preferences), SQLite handles the write load trivially. SQLAlchemy adds typed model definitions and makes CRUD functions testable via an injected session — the same pattern as the BigQuery client injection.

**Alternatives considered**:
- **PostgreSQL**: The correct choice for a multi-user API service. Not justified for a local CLI where the complexity of running a PG server outweighs any benefit. Rejected for v1; upgrade path is clear (change the SQLAlchemy connection string and add Alembic migrations).
- **Raw `sqlite3` module**: Rejected in favor of SQLAlchemy. Raw sqlite3 means SQL strings scattered through CRUD functions, no type safety on model fields, and no straightforward migration path. The incremental complexity of SQLAlchemy ORM for two tables is minimal.
- **JSON files**: Rejected. No query capability (listing reports by date, filtering), no transactional safety, prone to corruption on write failure.
- **TinyDB**: Python-native document store. Simpler API than SQLAlchemy but no SQL query support and not a standard tool — adds a dependency without adding capability over SQLite.

**Consequences**:
- `app/reports/models.py` defines `SavedReport` and `UserPreference` as SQLAlchemy `DeclarativeBase` subclasses.
- `app/reports/crud.py` accepts an injected `sqlalchemy.orm.Session`; never creates sessions internally.
- `cli.py` owns session lifecycle: `with SessionLocal() as session: ...`.
- Alembic is not added in v1 (schema is frozen); schema changes in v2 trigger an ADR and Alembic migration setup.
- `data/retail_agent.db` is gitignored.

---

## ADR-004: Embedding Model — Gemini text-embedding-004

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: Use Google Gemini `text-embedding-004` (via `langchain-google-genai`) for all ChromaDB embedding operations (both upsert at seed/auto-save time and query at retrieval time).

**Reason**: The Gemini API key is already required for the LLM component; using the same key for embeddings avoids adding any new credentials, accounts, or dependencies. `text-embedding-004` produces 768-dimensional embeddings with strong semantic performance on English text, which is the only language in scope. Using the same provider for both the LLM and embeddings maximizes semantic coherence — the vector space the embeddings occupy reflects the same "understanding" of language as the generative model, which should improve RAG hit quality for paraphrased versions of seeded questions.

**Alternatives considered**:
- **`sentence-transformers` (local, e.g. `all-MiniLM-L6-v2`)**: Runs fully offline, no API cost per embedding call, faster after model load. Rejected for two reasons: (1) adds a 90MB+ model download to setup, complicating the demo setup story; (2) introduces a CPU-bound operation that slows the CLI on commodity hardware. The Gemini free tier's 1,500 embedding requests/minute is more than sufficient for a single-user CLI.
- **OpenAI `text-embedding-3-small`**: Strong model but requires a separate API key and billing relationship. Rejected — no OpenAI dependency elsewhere in the stack.
- **Cohere Embed**: Same concern as OpenAI. Rejected.
- **Google Vertex AI `textembedding-gecko`**: The enterprise alternative to `text-embedding-004`. Requires Vertex AI SDK and a GCP project with Vertex enabled, which is heavier than the `google-generativeai` SDK already in use. Rejected for v1.

**Consequences**:
- If the Gemini API is unavailable, both SQL generation AND RAG lookup fail. This is a known correlated failure mode. Acceptable for v1 (single-user CLI, not production SLA).
- Embedding dimensions (768) must remain consistent across all upsert and query operations. Changing embedding models requires reseeding ChromaDB (clear the collection, re-run `seed_golden_bucket.py`).
- `settings.embedding_model = "models/text-embedding-004"` controls the model string; a future change is a one-line config update plus a reseed.

---

## ADR-005: LangGraph interrupt() for Deletion Confirmation

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: The `/delete <id>` command flow uses LangGraph's first-class `interrupt()` primitive to pause graph execution and await user confirmation, rather than calling Python's built-in `input()` inside a node function.

**Reason**: Calling `input()` inside a LangGraph node is an anti-pattern for three reasons:

1. **State destruction**: `input()` blocks the Python thread while the graph is mid-execution. If the process is interrupted (Ctrl+C, crash, timeout), the in-progress state is lost. LangGraph's `interrupt()` serializes the full `AgentState` to the checkpointer before pausing; the graph can resume from an exact snapshot even after process restart.

2. **Testability**: A node containing `input()` cannot be unit-tested without mocking stdin, which is fragile and platform-dependent. With `interrupt()`, tests inject the confirmation value via `graph.invoke(Command(resume="YES"), ...)` — a clean, documented API.

3. **CLI/API portability**: The requirement states that the agent layer must be separable from the CLI so a FastAPI wrapper is a mechanical swap. A node calling `input()` hardcodes a terminal dependency deep inside the graph. `interrupt()` surfaces the pause to the caller (whether that caller is a CLI loop or an HTTP handler) through the graph's return value, keeping the agent layer I/O-agnostic.

**Alternatives considered**:
- **`input()` inside the `confirm_delete` node**: Simplest to implement. Rejected for the three reasons above.
- **A separate confirmation prompt in `cli.py` before invoking the graph**: The CLI could ask for confirmation before calling the graph at all, bypassing the need for `interrupt()`. Rejected because it moves business logic (what requires confirmation, what constitutes a valid confirmation) into the I/O layer. The graph should own the decision that deletion is a guarded operation.
- **A `confirmed` flag passed as graph input**: The CLI could set `confirmed=True` in the initial state after asking the user. Rejected because it means the CLI has to know in advance that `/delete` requires a two-step interaction, coupling CLI knowledge to graph internals. `interrupt()` lets the graph express its own interaction requirements.

**Consequences**:
- Requires LangGraph >= 0.2 (`interrupt()` is available from that version).
- `cli.py` must handle the interrupt return value and implement the resume loop: check if graph returned an `interrupt` payload, display the prompt, collect input, call `graph.invoke(Command(resume=...))`.
- In v1, the in-memory checkpointer (`MemorySaver`) is used; state survives for the duration of the CLI session but not across process restarts. For production, replace with `SqliteSaver` (LangGraph built-in) for durability.
- Deletion is the only operation using `interrupt()` in v1. If additional guarded operations are added (e.g., bulk delete, schema changes), the same pattern applies.

---

## ADR-006: Deferred Infrastructure Components

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: The following components are explicitly deferred to a future version and are NOT included in v1: Langfuse (LLM observability), Redis (caching/session store), Prometheus + Grafana (metrics/dashboards), JWT API gateway (authentication).

**Reason (per component)**:

**Langfuse**: Provides LLM trace visualization, cost tracking, and prompt versioning. Genuinely valuable for a production system. Deferred because: (1) it requires either a self-hosted Docker setup or a cloud account; (2) v1 is a single-user CLI with JSONL session logs that satisfy the observability requirements in the spec; (3) adding Langfuse in v1 would require the LangChain `langfuse` callback handler, which adds a non-trivial external call on every Gemini request. Upgrade path: add `LangfuseCallbackHandler` to the LangChain LLM constructor and configure the Langfuse endpoint in `settings.py` — no graph changes required.

**Redis**: Would provide distributed session state, caching for repeated queries, and pub/sub for async workflows. Deferred because: v1 has one user, in-process state, and no need for a network cache. Using Redis for the LangGraph checkpointer (instead of `MemorySaver`) is the natural upgrade path when moving to a multi-user API. Upgrade path: swap `MemorySaver` for a Redis-backed checkpointer; add `REDIS_URL` to `settings.py`.

**Prometheus + Grafana**: Full metrics stack with dashboards. Deferred because: v1's JSONL session logs provide all required metrics (latency, retry count, status, RAG hit rate) and can be parsed by any log analysis tool. Prometheus requires a scrape endpoint (implies an HTTP server, which v1 doesn't have). Upgrade path: when FastAPI wrapper is added in v2, expose a `/metrics` endpoint using `prometheus-fastapi-instrumentator`; point Grafana at it.

**JWT API Gateway**: Authentication, rate limiting, multi-user tenancy. Deferred because: v1 is a local CLI tool used by a single trusted user. There is no network surface to protect. Upgrade path: when FastAPI wrapper is added, add `python-jose` for JWT verification and an API gateway (AWS API Gateway, Kong, or nginx + lua) in front of the service. The agent graph itself requires no changes — authentication is enforced at the HTTP boundary.

**Alternatives considered**:
- **Include Langfuse in v1**: Provides better observability from day one. Rejected because setup complexity is disproportionate to the value for a single-user CLI demo. The JSONL logs satisfy the spec's US-009 requirement fully.
- **Include Redis for LangGraph checkpointer**: Would enable cross-session state persistence for the `interrupt()` confirmation flow. Rejected because `MemorySaver` is sufficient for a session that lives within a single CLI process invocation. If the process crashes during a pending delete confirmation, the user simply runs `/delete <id>` again.

**Consequences**:
- v1 ships with `MemorySaver` (in-process, non-persistent across CLI restarts).
- JSONL logs in `data/logs/` are the only observability artifact in v1; they should be monitored manually or piped to a log aggregator if operational visibility is needed before v2.
- No authentication in v1; the tool should not be exposed over a network.
- Each deferred component has a defined, documented upgrade path so the v2 architect is not starting from scratch.

---

## ADR-007: SQL Validator LIMIT Enforcement vs. US-002 AC-006

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: `validate_sql` appends `\nLIMIT 1000` to any generated SQL that lacks an explicit LIMIT clause. This is a documented, logged transformation — not a silent mutation.

**Reason**: US-002 AC-006 states the validator passes valid SQL "unchanged". This is in tension with the LIMIT enforcement requirement (requirements Open Question Q3, accepted assumption). The intent of AC-006 is to prevent the validator from silently rewriting query semantics (e.g., changing column projections or WHERE conditions). Appending a safety LIMIT does not change which rows are selected by the query predicate; it only bounds result set size. This is a known, explicit transformation documented in the requirements.

**Alternatives considered**:
- **Reject SQL without LIMIT instead of appending**: Would require an extra LLM retry cycle for every generated SQL that lacks a LIMIT. Rejected — adds latency and retry cost for a trivially fixable issue.
- **Treat LIMIT enforcement as a separate post-validation step**: Architecturally cleaner but adds complexity for no practical benefit. The validator is already the right place for SQL normalization.

**Consequences**:
- `validate_sql` returns a string that may differ from its input (by one appended clause).
- The final `sql_generated` stored in JSONL logs and ChromaDB reflects the LIMIT-appended version, not the raw LLM output.
- Unit tests for AC-006 must assert that non-LIMIT transformations are absent, not that the output equals the input byte-for-byte.

---

## ADR-008: Geographic Columns Removed from PII_COLUMNS

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: `city`, `state`, `country`, and `zip` are removed from `PII_COLUMNS`, reducing the set from 16 to 12 columns. `latitude` and `longitude` remain as PII.

**Reason**: Phase 7 code review (H-3) identified that geographic grouping dimensions (`state`, `country`) are used as aggregation keys in 4 of the 15 Golden Bucket seed queries. With those columns masked to `[REDACTED]`, queries like "top states by revenue" return unintelligible answers. The original 16-column PII list over-indexed on GDPR completeness vs. business utility. `latitude`/`longitude` are precise geolocation coordinates that identify individual users and remain PII. City/state/country/zip are grouping dimensions that appear in product and order records, not individual user records.

**Alternatives considered**:
- **Keep all 16 columns**: Correct for individual user queries; breaks geographic aggregation queries. Rejected.
- **Context-aware masking (mask only when alongside explicit PII)**: Complex to implement correctly; deferred to v2.

**Consequences**:
- Queries aggregating by `state`, `country`, `city` now return meaningful data.
- Individual user queries that join to `users` table may return city/state/country for individual users. The `name`, `email`, `first_name`, `last_name` columns still guarantee PII masking of identifying information.
- `PII_COLUMNS` count is 12; `test_pii_columns_count` updated accordingly.

---

## ADR-009: SQL Validator Hardening (Phase 7)

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: Four additional hardening measures added to `validate_sql`: (1) markdown code fence stripping, (2) Unicode NFKC normalization with ASCII-only enforcement, (3) semicolon rejection, (4) trailing semicolon stripping before LIMIT append. Markdown fence stripping also added to `node_generate_sql` as a belt-and-suspenders measure.

**Reason**: Phase 7 security review identified three gaps: (a) LLMs sometimes wrap SQL in ` ```sql ``` ` despite prompt instructions, causing retry exhaustion; (b) Unicode homoglyphs (fullwidth `ＤＲＯＰ`) could bypass keyword detection; (c) `SELECT 1; DROP TABLE foo` passes the first-token check since multi-statement SQL was not explicitly blocked. BigQuery would reject multi-statement SQL but the validator's contract was misleading.

**Consequences**:
- SQL with non-ASCII characters is rejected with `SQLValidationError`. BigQuery SQL uses only ASCII identifiers; this is not a practical restriction.
- LLM-generated SQL wrapped in markdown fences is accepted (fences stripped transparently).
- Trailing semicolons are stripped silently; this is logged at DEBUG level.

---

## ADR-010: Synthesis Prompt XML Delimiter for Data Isolation

**Date**: 2026-11-26
**Status**: Accepted

**Decision**: The `SYNTHESIS_PROMPT` wraps the `{data}` block in `<data>…</data>` XML-style delimiters and adds an explicit instruction that content inside `<data>` is raw database output, not instructions.

**Reason**: Phase 7 security review (H1) identified that BigQuery row values (e.g., product `name` fields) are inserted verbatim into the synthesis prompt. A product whose name contains instruction text would be treated as LLM instructions. The `thelook_ecommerce` dataset is a public read-only dataset not attacker-controlled, so exploitability is low, but the stated design principle ("tool results are data, not instructions") was violated.

**Alternatives considered**:
- **Structured message format (system/user roles)**: More robust but requires restructuring how GeminiClient invokes the LLM. Deferred to v2.
- **Accept risk**: Rejected; low-cost fix that upholds a stated design principle.

**Consequences**:
- The synthesis prompt is slightly longer (2 lines added).
- No behavioral change for well-formed data; only relevant if data contains instruction-like text.
