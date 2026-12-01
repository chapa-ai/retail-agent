# Implementation Plan: Retail Data Analysis Agent

**Version**: 1.0
**Date**: 2026-11-26
**Based on**: `docs/tech-design.md` v1.0, `docs/requirements.md` v1.0
**Status**: Ready for implementation

---

## Parallel Execution Map

Iterations with no shared dependencies can be worked simultaneously by separate implementers:

- Iterations 2, 3, 4, 5, 6, 7, and 8 can all start immediately after Iteration 1 completes — they are independent infrastructure modules.
- Iteration 9 is the synchronization point: it cannot begin until all of 2–8 are complete.
- Iterations 10–15 are strictly sequential after Iteration 9.
- Iteration 14 (seed script) depends only on Iterations 2 and 6, so it can be started as soon as those two finish — it does not need to wait for the full sequential chain.

```
Iteration 1  (scaffold)
    ├── Iteration 2  (SQL validator)       ─┐
    ├── Iteration 3  (PII masker)           │
    ├── Iteration 4  (BQ client + mock)     │  all parallelizable
    ├── Iteration 5  (SQLite models/CRUD)   │
    ├── Iteration 6  (ChromaDB retriever)   │
    ├── Iteration 7  (observability)        │
    └── Iteration 8  (Gemini LLM client)   ─┘
         │
    Iteration 9  (LangGraph state + graph skeleton)
         │
    Iteration 10 (agent tools)
         │
    Iteration 11 (full agent graph with LLM)
         │
    Iteration 12 (delete confirmation flow)
         │
    Iteration 13 (CLI entry point)
         │
    Iteration 14 (Golden Bucket seed script)  ← also startable after Iterations 2 + 6
         │
    Iteration 15 (end-to-end smoke test)
```

---

## Rollback Index

Iterations that create or modify **persistent state** are marked with a Rollback field:

- Iteration 5 — creates SQLite schema on disk
- Iteration 6 — creates ChromaDB collection on disk
- Iteration 14 — writes seed data to ChromaDB

---

## Requirements Traceability Shorthand

| Code | Meaning |
|---|---|
| US-001 AC-002 | User Story 001, Acceptance Criterion 002 |
| NFR-SEC | Non-Functional Requirement — Security |
| NFR-TEST | Non-Functional Requirement — Testability |
| NFR-OBS | Non-Functional Requirement — Observability |

---

### Iteration 1: Project Scaffold

**Goal**: A developer can clone the repo, run `pip install -e .[dev]`, copy `.env.example` to `.env`, and import `from app.config import settings` successfully in a Python REPL.

**Files**:
- `pyproject.toml` — project metadata, all runtime dependencies (`langchain-google-genai`, `langgraph`, `chromadb`, `sqlalchemy`, `pydantic-settings`, `rich`, `tenacity`), dev dependencies (`pytest`, `pytest-cov`, `pytest-asyncio`), entry-point `retail-agent = "app.cli:main"`
- `.env.example` — all required env-var keys with placeholder values and inline comments (`GEMINI_API_KEY`, `GCP_PROJECT_ID`, `CHROMA_PERSIST_DIR`, `SQLITE_DB_PATH`, `LOG_DIR`)
- `app/__init__.py` — empty; marks `app` as a package
- `app/config.py` — `Settings(BaseSettings)` exactly as specified in tech-design Section 3; module-level `settings = Settings()` singleton
- `tests/__init__.py` — empty; marks `tests` as a package

**Depends on**: none

**Done criteria**:
- [ ] `pip install -e .[dev]` completes without error on a clean virtualenv
- [ ] `python -c "from app.config import settings; print(settings.rag_similarity_threshold)"` prints `0.9` when `.env` contains a dummy `GEMINI_API_KEY`
- [ ] All thirteen `Settings` fields resolve to their documented defaults when only `GEMINI_API_KEY` is set
- [ ] `.env.example` lists every key that `Settings` requires (a test reads both and asserts parity)
- [ ] `pytest tests/` exits 0 (no tests yet, but collection must succeed)

**Tests**: `tests/test_config.py` — instantiates `Settings` with a mock env, asserts each field's default value, asserts a `ValidationError` is raised when `gemini_api_key` is absent

**Effort**: S

---

### Iteration 2: SQL Validator

**Goal**: The SQL validator correctly accepts safe SELECT statements and rejects all mutation, DDL, and comment-bypass attempts, with 100% branch coverage.

**Files**:
- `app/bq/__init__.py` — empty package marker
- `app/bq/validator.py` — `validate_sql(sql: str) -> str` and `SQLValidationError(ValueError)`; steps: strip `--` comments, strip `/* */` block comments, assert first token is `SELECT`, scan for forbidden tokens, append `LIMIT 1000` if absent
- `tests/bq/__init__.py` — empty package marker
- `tests/bq/test_validator.py` — full unit test suite

**Depends on**: Iteration 1

**Done criteria**:
- [ ] `validate_sql("SELECT id FROM orders")` returns the string with `\nLIMIT 1000` appended, since no LIMIT was present (US-002 AC-001)
- [ ] `validate_sql("SELECT id FROM orders LIMIT 50")` does not append a second LIMIT
- [ ] Each of the 13 forbidden tokens (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `TRUNCATE`, `MERGE`, `EXECUTE`, `EXEC`, `CALL`, `GRANT`, `REVOKE`) raises `SQLValidationError` when present in an otherwise valid SELECT (US-002 AC-002)
- [ ] `validate_sql("-- comment\nDELETE FROM orders")` raises `SQLValidationError` (US-002 AC-003)
- [ ] `validate_sql("/* DROP TABLE users */\nSELECT 1")` passes (block comment stripped correctly)
- [ ] `validate_sql("  select id from orders")` passes case-insensitively (US-002 AC-001)
- [ ] `validate_sql("")` and `validate_sql("   ")` raise `SQLValidationError`
- [ ] Token matching is whole-token: `"SELECTFOO"` does not match as `SELECT`
- [ ] `pytest tests/bq/test_validator.py --cov=app/bq/validator --cov-fail-under=100` passes (NFR-TEST)

**Tests**: `tests/bq/test_validator.py` — parametrized over all 13 forbidden tokens, comment-bypass combinations, LIMIT enforcement (absent/present), case variations, empty input, substring-not-token edge cases

**Effort**: M  *(revised from S — 100% branch coverage over 13 parametrized tokens + comment-bypass cases requires thorough parametrization)*

**Note on US-002 AC-006**: AC-006 states the validator passes valid SQL "unchanged". This is in tension with LIMIT enforcement (which appends `\nLIMIT 1000`). Interpretation: AC-006 means no silent semantic changes — appending a safety LIMIT is a documented, logged transformation, not a silent mutation. The done criterion for LIMIT enforcement (present above) overrides the literal reading of AC-006 for queries lacking an explicit LIMIT. Document this in `docs/decisions.md` as ADR-007.

---

### Iteration 3: PII Masker

**Goal**: The PII masker replaces every PII column value with `[REDACTED]`, never mutates its input, and raises `AllPIIError` when every column in the result is a PII column.

**Files**:
- `app/bq/masker.py` — `PII_COLUMNS: frozenset[str]` constant (the exact 16-column list from requirements); `mask_pii(rows: list[dict]) -> list[dict]`; `AllPIIError(ValueError)`; never mutates input (returns new list of new dicts)
- `tests/bq/test_masker.py` — full unit test suite

**Depends on**: Iteration 1

**Done criteria**:
- [ ] `mask_pii([{"email": "a@b.com", "order_id": 1}])` returns `[{"email": "[REDACTED]", "order_id": 1}]` (US-003 AC-001)
- [ ] All 16 PII column names from requirements Section 4 are masked when present, verified by a parametrized test over each name (US-003 AC-001)
- [ ] Column name matching is case-insensitive: `"EMAIL"`, `"Email"`, and `"email"` all trigger masking (NFR-SEC)
- [ ] A result with no PII columns passes through unmodified and the original list object is not the same object as the returned list (immutability — US-003 AC-002)
- [ ] `mask_pii([{"email": "x", "first_name": "y"}])` raises `AllPIIError` (all columns are PII — US-003 AC-005)
- [ ] `mask_pii([])` returns `[]` without error
- [ ] `PII_COLUMNS` is defined once in `masker.py` and not re-declared in any other module (NFR-SEC)
- [ ] `pytest tests/bq/test_masker.py --cov=app/bq/masker --cov-fail-under=100` passes

**Tests**: `tests/bq/test_masker.py` — parametrized over all 16 PII columns, mixed-case variants, empty input, all-PII edge case, non-PII passthrough, immutability assertion

**Effort**: S

---

### Iteration 4: BigQuery Client ABC and MockBigQueryClient

**Goal**: A `MockBigQueryClient` returns deterministic fixture data for recognized query keywords, and the ABC contract is enforced, so any future real client can substitute transparently.

**Files**:
- `app/bq/client.py` — `BigQueryClient(ABC)` with abstract method `run_query(sql: str) -> list[dict]`; `MockBigQueryClient(BigQueryClient)` reading from `fixtures/bq_fixtures.json` with keyword matching; `RealBigQueryClient(BigQueryClient)` stub raising `NotImplementedError`
- `fixtures/bq_fixtures.json` — fixture rows covering: orders by month, top products by revenue, return rate by category, customer count by country, order items by status, `users` table rows (with PII columns present for masker integration) — enough to back all 10–15 seed trios
- `tests/bq/test_client.py` — unit tests for `MockBigQueryClient` and ABC enforcement

**Depends on**: Iteration 1

**Done criteria**:
- [ ] `MockBigQueryClient().run_query("SELECT ... orders ...")` returns a non-empty `list[dict]` (NFR-TEST)
- [ ] `MockBigQueryClient().run_query("SELECT ... products ...")` returns fixture rows distinct from orders fixture rows
- [ ] `users`-related queries return rows that include PII column keys (so masker tests are meaningful downstream)
- [ ] `RealBigQueryClient().run_query("SELECT 1")` raises `NotImplementedError`
- [ ] Attempting to instantiate a subclass of `BigQueryClient` without implementing `run_query` raises `TypeError` (ABC contract)
- [ ] Each `MockBigQueryClient.run_query` call returns a fresh copy of the data, not the same list object
- [ ] `pytest tests/bq/test_client.py` passes

**Tests**: `tests/bq/test_client.py` — fixture keyword matching for all table types, ABC enforcement, copy-not-reference assertion

**Effort**: M

---

### Iteration 5: SQLite Models and CRUD

**Goal**: All six CRUD functions operate correctly against an in-memory SQLite database, covering save, list, view, delete, and preference get/set.

**Files**:
- `app/reports/__init__.py` — empty package marker
- `app/reports/models.py` — `Base`, `SavedReport`, `UserPreference` as specified in tech-design Section 4; `get_engine(db_path: str)` factory and `init_db(engine)` calling `Base.metadata.create_all`
- `app/reports/crud.py` — `save_report`, `list_reports`, `get_report`, `delete_report`, `get_preference`, `set_preference` all accepting an injected `Session`
- `tests/reports/__init__.py` — empty package marker
- `tests/reports/test_crud.py` — full CRUD test suite using in-memory SQLite

**Depends on**: Iteration 1

**Rollback**: If this iteration is abandoned mid-way and a SQLite file has been created by manual testing, delete `data/retail_agent.db`. The `create_all` call is idempotent for a fresh file; no Alembic migration is needed in v1.

**Done criteria**:
- [ ] `save_report(session, name="Q1 Revenue", question="...", sql="SELECT...", answer="...")` returns a `SavedReport` with an auto-assigned integer `id` (US-004 AC-001)
- [ ] `list_reports(session)` returns all saved reports in insertion order (US-004 AC-002)
- [ ] `list_reports(session)` returns an empty list when no reports exist (US-004 AC-004 — CLI display will show "No saved reports yet.")
- [ ] `get_report(session, id=999)` returns `None` for a non-existent ID (US-004 AC-006)
- [ ] `delete_report(session, id)` returns `True` on success and `False` for a non-existent ID (US-005 AC-002)
- [ ] `set_preference(session, "verbosity", "brief")` followed by `get_preference(session, "verbosity")` returns `"brief"` (US-010 AC-001)
- [ ] Calling `set_preference` a second time with the same key updates the value and `updated_at` timestamp (upsert behaviour)
- [ ] `get_preference(session, "nonexistent")` returns `None` without error
- [ ] All tests use `sqlite:///:memory:`; no file is created on disk during the test run
- [ ] `pytest tests/reports/test_crud.py --cov=app/reports --cov-fail-under=90` passes

**Tests**: `tests/reports/test_crud.py` — pytest fixture providing a fresh in-memory session per test, parametrized over CRUD operations, delete non-existent, preference upsert

**Effort**: M

---

### Iteration 6: ChromaDB Retriever

**Goal**: `query_golden_bucket` returns a hit when similarity is above threshold and a miss otherwise, `upsert_golden_bucket` writes entries with correct document structure, and both functions handle ChromaDB errors non-fatally.

**Files**:
- `app/rag/__init__.py` — empty package marker
- `app/rag/retriever.py` — `GoldenBucketResult(TypedDict)` with fields `hit`, `sql`, `report_summary`, `similarity`; `query_golden_bucket(question, chroma_client) -> GoldenBucketResult`; `upsert_golden_bucket(question, sql, report_summary, tables_used, chroma_client) -> None`; cold-start (empty collection) handled gracefully; ChromaDB errors caught with WARN log and non-fatal return
- `tests/rag/__init__.py` — empty package marker
- `tests/rag/test_retriever.py` — unit tests using `unittest.mock.MagicMock` to simulate ChromaDB responses

**Depends on**: Iteration 1

**Rollback**: If a persistent ChromaDB directory was created during manual testing, delete `data/chroma/`. The collection is recreated by `upsert_golden_bucket` and the seed script; no data is lost that cannot be re-seeded.

**Done criteria**:
- [ ] When the mocked ChromaDB returns `distance=0.08`, `query_golden_bucket` returns `{"hit": True, "similarity": 0.92}` (US-001 AC-003)
- [ ] When the mocked ChromaDB returns `distance=0.15`, `query_golden_bucket` returns `{"hit": False, "similarity": 0.85}` (US-001 AC-002)
- [ ] When the mocked ChromaDB returns an empty result list (cold start), `query_golden_bucket` returns `{"hit": False, "similarity": 0.0}` without raising (tech-design Edge Case 4)
- [ ] When ChromaDB raises during query, `query_golden_bucket` returns `{"hit": False, "similarity": 0.0}` without propagating the exception (US-007 AC-003)
- [ ] `upsert_golden_bucket` calls the ChromaDB client's upsert method with `id = sha256(question)[:16]` as the document ID
- [ ] `upsert_golden_bucket` does not raise when ChromaDB raises (US-007 AC-003)
- [ ] The `0.90` similarity threshold is read from `settings.rag_similarity_threshold`, not hardcoded in the function body
- [ ] `pytest tests/rag/test_retriever.py --cov=app/rag/retriever --cov-fail-under=90` passes

**Tests**: `tests/rag/test_retriever.py` — mock ChromaDB for hit/miss/cold-start/error paths, upsert document structure assertion, threshold-from-settings assertion

**Effort**: M

---

### Iteration 7: Observability Logger

**Goal**: The session logger writes exactly one valid JSONL line per call containing all nine required fields, never includes raw question text or row data, and fails gracefully when the log directory is unwritable.

**Files**:
- `app/observability/__init__.py` — empty package marker
- `app/observability/logger.py` — `log_session(session_id, question, rag_hit, sql_generated, retry_count, bq_rows_returned, latency_ms, status, log_dir) -> None`; computes `question_hash` as SHA-256 of normalized (stripped, lowercased) question truncated to 16 hex chars; writes one JSON line to `{log_dir}/session_{session_id}.jsonl`; catches all I/O exceptions and writes to `stderr` without raising
- `tests/observability/__init__.py` — empty package marker
- `tests/observability/test_logger.py` — unit tests using `tmp_path` pytest fixture

**Depends on**: Iteration 1

**Done criteria**:
- [ ] `log_session(...)` creates `logs/session_<id>.jsonl` with one JSON line parseable by `json.loads` containing all nine fields from NFR-OBS (US-009 AC-001)
- [ ] The JSON line contains no key beyond the nine specified fields
- [ ] `question_hash` is the first 16 hex chars of SHA-256 of the normalized question — the raw question string does not appear anywhere in the file (US-009 AC-003)
- [ ] `bq_rows_returned` serializes as JSON `null` when passed `None` (failure path)
- [ ] Calling `log_session` twice with the same `session_id` appends a second line to the same file (US-009 AC-004 — JSONL semantics)
- [ ] When `log_dir` is a non-writable path, `log_session` writes to `stderr` and does not raise (US-009 AC-005)
- [ ] `pytest tests/observability/test_logger.py --cov=app/observability/logger --cov-fail-under=90` passes

**Tests**: `tests/observability/test_logger.py` — uses `tmp_path` for file creation, asserts no raw question in output, asserts hash correctness against a known input, asserts JSONL append behaviour, simulates unwritable directory with `unittest.mock.patch`

**Effort**: S

---

### Iteration 8: Gemini LLM Client with Rate-Limit Backoff

**Goal**: The Gemini client retries on HTTP 429 with exponential backoff and jitter, raises `GeminiUnavailableError` after 60 seconds cumulative wait, and immediately re-raises all non-429 errors — all verified without making real API calls.

**Files**:
- `app/llm/__init__.py` — empty package marker
- `app/llm/gemini.py` — `GeminiUnavailableError(Exception)`; `GeminiClient` wrapping `langchain_google_genai.ChatGoogleGenerativeAI`; `invoke_llm(prompt: str, on_wait: Callable[[float], None] | None = None) -> str` with exponential backoff `base × 2^attempt × (1 ± jitter)` on `ResourceExhausted`; `get_embedding(text: str) -> list[float]`; backoff parameters read from `settings`
- `tests/llm/__init__.py` — empty package marker
- `tests/llm/test_gemini.py` — unit tests with mocked `ChatGoogleGenerativeAI` and mocked `time.sleep`

**Depends on**: Iteration 1

**Done criteria**:
- [ ] When the mocked LLM raises `ResourceExhausted` once then succeeds, `invoke_llm` returns the success value and `time.sleep` was called exactly once (US-008 AC-001)
- [ ] The sleep duration on attempt 0 is in the range `[0.8, 1.2]` seconds (base=1.0, ±20% jitter) (US-008 AC-001)
- [ ] The sleep duration on attempt 1 is in the range `[1.6, 2.4]` seconds (US-008 AC-001)
- [ ] When cumulative sleep would exceed `settings.rate_limit_max_sleep` (60s), `invoke_llm` raises `GeminiUnavailableError` before making another API call (US-008 AC-003)
- [ ] When the LLM raises a non-`ResourceExhausted` exception, `invoke_llm` re-raises it immediately with zero `time.sleep` calls (US-008 AC-004)
- [ ] The `on_wait` callback is called with the sleep duration before each sleep, enabling the CLI to display a spinner (US-008 AC-002)
- [ ] `get_embedding` calls the embedding model and returns a `list[float]`
- [ ] `pytest tests/llm/test_gemini.py --cov=app/llm/gemini --cov-fail-under=90` passes

**Tests**: `tests/llm/test_gemini.py` — patches `ChatGoogleGenerativeAI` and `time.sleep`; parametrized over: single retry success, max-sleep exceeded, non-429 immediate raise, `on_wait` callback invocation count

**Effort**: M

---

### Iteration 9: LangGraph State and Graph Skeleton

**Goal**: The LangGraph graph compiles without error, all ten nodes are registered with stub implementations, all edges and conditional routing functions are declared, and routing is verified with controlled state values — no LLM calls occur.

**Files**:
- `app/agent/__init__.py` — empty package marker
- `app/agent/state.py` — `AgentState(TypedDict)` with all 16 fields and `operator.add` annotation on `messages`, exactly as specified in tech-design Section 4
- `app/agent/graph.py` — `build_graph(bq_client: BigQueryClient, chroma_client, db_session) -> CompiledGraph`; all ten nodes registered as stubs (each returns state unchanged); all edges and conditional routing functions declared; `MemorySaver` checkpointer wired
- `tests/agent/__init__.py` — empty package marker
- `tests/agent/test_graph_routing.py` — routing unit tests invoking the stub graph with crafted state

**Depends on**: Iterations 2, 3, 4, 5, 6, 7, 8

**Done criteria**:
- [ ] `build_graph(bq_client=MockBigQueryClient(), chroma_client=MagicMock(), db_session=MagicMock())` returns a compiled graph without error
- [ ] Invoking with `command=None` (natural language question) routes to `rag_lookup` as the first node (US-001 AC-002)
- [ ] Invoking with `command="/list"` routes to `handle_command` as the first node, skipping `rag_lookup`
- [ ] The routing function after `rag_lookup` returns `"execute_query"` when `rag_hit=True`, `"generate_sql"` when `rag_hit=False` and question is in-scope, and `"log_session"` when the question is classified out-of-scope (US-001 AC-005)
- [ ] `rag_lookup` includes an intent check: if the question contains no business-data keywords and matches a heuristic out-of-scope pattern (e.g., weather, sports, general knowledge), `state["status"]` is set to `"out_of_scope"` and `state["answer"]` is set to a scope error message before routing to `log_session` (US-001 AC-005)
- [ ] The routing function after `validate_sql` returns `"generate_sql"` when `sql_attempts < 2` and `"log_session"` when `sql_attempts == 2` (US-002 AC-004, AC-005)
- [ ] The routing function after `confirm_delete` returns `"handle_command"` when `confirmed=True` and `"log_session"` when `confirmed=False` (US-005 AC-002, AC-003)
- [ ] All ten node names are registered: `rag_lookup`, `generate_sql`, `validate_sql`, `execute_query`, `mask_pii`, `synthesize_answer`, `save_to_chromadb`, `handle_command`, `confirm_delete`, `log_session`
- [ ] `pytest tests/agent/test_graph_routing.py` passes

**Tests**: `tests/agent/test_graph_routing.py` — invokes the stub graph with controlled state values; asserts node execution order based on routing logic alone

**Effort**: M

---

### Iteration 10: Agent Tools

**Goal**: All `@tool`-decorated functions in `tools.py` work correctly when called directly with injected dependencies — covering BigQuery query execution, PII masking, ChromaDB upsert, and all five SQLite-backed report/preference tools.

**Files**:
- `app/agent/tools.py` — `query_golden_bucket_tool`, `run_sql_tool`, `save_report_tool`, `list_reports_tool`, `view_report_tool`, `delete_report_tool`, `set_preference_tool`, `get_preferences_tool`; all decorated with `@tool`; dependencies injected via closures or partials (no global singletons); `run_sql_tool` calls `validate_sql` then the BQ client then `mask_pii`; raises `SQLValidationError` and `BQExecutionError` with structured messages
- `tests/agent/test_tools.py` — unit tests for all eight tools with mocked dependencies

**Depends on**: Iterations 2, 3, 4, 5, 6

**Done criteria**:
- [ ] `run_sql_tool` with a valid SELECT returns `{"rows": [...], "row_count": N}` with PII columns masked (US-001 AC-004, US-003 AC-003)
- [ ] `run_sql_tool` with a mutation SQL raises `SQLValidationError` (US-002 AC-001)
- [ ] `save_report_tool` returns the string `"Report 'name' saved with ID 1."` (US-004 AC-001)
- [ ] `list_reports_tool` returns `"No saved reports yet."` on empty DB (US-004 AC-004)
- [ ] `view_report_tool` with a non-existent ID returns `"Report 999 not found."` (US-004 AC-006)
- [ ] `delete_report_tool` sets `pending_delete_id` in the returned state update and does NOT call `crud.delete_report` directly (US-005 AC-001 — interrupt-gated)
- [ ] `set_preference_tool` with an unsupported key returns the `"Unknown preference key"` message (US-010 AC-003)
- [ ] `query_golden_bucket_tool` returns `{"hit": False, "similarity": 0.0}` when ChromaDB mock returns empty results (US-001 AC-002)
- [ ] `pytest tests/agent/test_tools.py --cov=app/agent/tools --cov-fail-under=85` passes

**Tests**: `tests/agent/test_tools.py` — each tool tested in isolation with mock dependencies; covers success and error paths for every tool

**Effort**: M

---

### Iteration 11: Full Agent Graph with LLM

**Goal**: The `generate_sql` and `synthesize_answer` nodes are wired to the real `GeminiClient`, the SQL retry loop increments `sql_attempts` correctly, and the full happy path (RAG miss) completes end-to-end using mocked Gemini and `MockBigQueryClient`.

**Files**:
- `app/agent/graph.py` — replace stub `generate_sql` and `synthesize_answer` node implementations with real implementations calling `GeminiClient`; wire `sql_attempts` increment; wire error routing from `execute_query` back to `generate_sql` when `sql_attempts < 2`; wire `save_to_chromadb` node to call `upsert_golden_bucket` (non-fatal on failure)
- `app/agent/prompts.py` — SQL generation system prompt including schema context for all four `thelook_ecommerce` tables; synthesis system prompt; retry prompt template including previous SQL and BQ error message
- `tests/agent/test_graph_llm.py` — integration-style tests with mocked Gemini and `MockBigQueryClient`

**Depends on**: Iterations 8, 9, 10

**Risk**: Highest-complexity iteration — wires live LLM calls and retry logic into the graph. If this iteration destabilizes routing, revert `graph.py` to the Iter 9 stub version from VCS. The routing tests from Iter 9 (`tests/agent/test_graph_routing.py`) must remain green throughout; run them before and after every change in this iteration.

**Rollback**: `git checkout HEAD~1 -- app/agent/graph.py app/agent/prompts.py` restores the Iter 9 stub graph. No persistent state (SQLite, ChromaDB) is modified by this iteration's code changes.

**Done criteria**:
- [ ] With mocked Gemini returning a valid SELECT, the full RAG-miss path produces a non-empty `answer` in state and `status="success"` (US-001 AC-004)
- [ ] With mocked Gemini returning invalid SQL on attempt 1 and valid SQL on attempt 2, `sql_attempts` ends at `2` and `status="success"` (US-006 AC-001, AC-002)
- [ ] With mocked BQ returning an error on both attempts, `status="failed"` and `answer` contains the user-facing retry error string (US-006 AC-003)
- [ ] `synthesize_answer` receives `masked_result` in its Gemini prompt, never `bq_result` — verified by asserting the mocked Gemini call arguments contain no PII column values (US-003 AC-003)
- [ ] `save_to_chromadb` node executes only on the success path, not on failure paths (US-007 AC-002)
- [ ] When `upsert_golden_bucket` raises inside `save_to_chromadb`, the node catches it, the WARN log is written, and `status` remains `"success"` (US-007 AC-003)
- [ ] `pytest tests/agent/test_graph_llm.py` passes

**Tests**: `tests/agent/test_graph_llm.py` — patches `GeminiClient.invoke_llm`; exercises: success path, retry-then-succeed, retry-exhausted, ChromaDB-write-failure path

**Effort**: L

---

### Iteration 12: Delete Confirmation Flow

**Goal**: The `confirm_delete` node correctly uses LangGraph `interrupt()` to pause execution; resuming with `YES` deletes the report; resuming with anything else cancels — all verified in an integration test without a real terminal.

**Files**:
- `app/agent/graph.py` — implement `confirm_delete` node: calls `interrupt({"prompt": "..."})`, receives resume value, sets `state["confirmed"] = resume_value.strip() == "YES"`, clears `pending_delete_id` on cancel; implement the `handle_command` delete-execution branch gated on `confirmed=True` and `pending_delete_id is not None`
- `tests/agent/test_delete_flow.py` — integration tests for the full delete command flow using in-memory SQLite and `Command(resume=...)`

**Depends on**: Iterations 9, 10, 11

**Done criteria**:
- [ ] Invoking the graph with `command="/delete 1"` on an existing report causes the graph to pause (invoke returns) with an interrupt payload containing the prompt string (US-005 AC-001)
- [ ] Resuming with `Command(resume="YES")` deletes the report from SQLite and `answer` contains `"Report 1 deleted."` (US-005 AC-002)
- [ ] Resuming with `Command(resume="yes")` (lowercase) does NOT delete the report and `answer` contains `"Deletion cancelled."` (US-005 AC-003)
- [ ] Resuming with `Command(resume="")` (blank) does NOT delete the report (US-005 AC-003)
- [ ] Invoking with `command="/delete 999"` for a non-existent ID returns `"Report 999 not found."` immediately without pausing (US-005 AC-005)
- [ ] After a cancellation, `pending_delete_id` is `None` in the final state
- [ ] No path through `handle_command` calls `crud.delete_report` without `confirmed=True` being set by the `confirm_delete` node (NFR — interrupt-gated deletion)
- [ ] `pytest tests/agent/test_delete_flow.py` passes

**Tests**: `tests/agent/test_delete_flow.py` — uses in-memory SQLite with a pre-seeded report; drives the graph through the full interrupt-resume cycle for YES, non-YES, blank, and non-existent-ID cases

**Effort**: M

---

### Iteration 13: CLI Entry Point

**Goal**: The CLI starts, displays the welcome screen, routes natural-language questions and slash commands to the graph, handles interrupt prompts by collecting follow-up input and resuming the graph, and exits cleanly on `/quit` and `Ctrl+C`.

**Files**:
- `app/cli.py` — `main()` entry point; `rich.Console` for all output (no bare `print()`); `while True` loop; command detection (`/` prefix); `KeyboardInterrupt` handler; interrupt-resume flow using `Command(resume=...)`; `/help` and `/?` output; all ten supported commands routed; zero business logic (pure I/O marshalling)
- `tests/test_cli.py` — CLI tests using mocked graph and scripted `input()` sequences

**Depends on**: Iterations 11, 12

**Done criteria**:
- [ ] `main()` with a mocked graph returning an answer prints that answer via `rich.Console` (US-001 AC-001)
- [ ] Blank input does not invoke the graph and prints a prompt message (US-001 AC-006)
- [ ] `/help` and `/?` print the commands table without invoking the graph (US-012 AC-001)
- [ ] `/quit` and `/exit` exit with code 0 and print a farewell message (US-012 AC-003)
- [ ] `KeyboardInterrupt` caught at the main loop level exits with code 0 and no stack trace (US-012 AC-003, US-005 AC-004)
- [ ] When the graph returns an interrupt payload, the CLI reads a follow-up input and calls `graph.invoke(Command(resume=user_input), ...)` (US-005 AC-001)
- [ ] The welcome screen includes the system name, the dataset name (`bigquery-public-data.thelook_ecommerce`), and a prompt to type `/help` (US-012 AC-002)
- [ ] When a question answer is displayed and `rag_hit=True` in the graph output, the CLI prefixes the answer with a cache-hit indicator (e.g., `[cached]`) or similar visual cue (US-001 AC-003)
- [ ] No bare `print()` calls exist in `cli.py` — grep assertion in test
- [ ] `pytest tests/test_cli.py` passes

**Tests**: `tests/test_cli.py` — patches `build_graph` and `input()` with scripted inputs; asserts `rich.Console` output for each command type; asserts exit codes

**Effort**: M

---

### Iteration 14: Golden Bucket Seed Script

**Goal**: Running `python scripts/seed_golden_bucket.py` populates ChromaDB with 10–15 validated Q→SQL→Report trios covering diverse question types, is idempotent on re-run, and skips any entry whose SQL fails validation.

**Files**:
- `scripts/__init__.py` — empty (makes scripts importable for testing)
- `scripts/seed_golden_bucket.py` — standalone script; hardcoded list of 10–15 trios covering: monthly revenue, top products by revenue, return rate by category, customer count by country, orders by status, average order value, top brands by sales, GMV by month, new vs returning customers, revenue by product category, repeat purchase rate; each SQL validated with `validate_sql` before upsert; prints count of inserted/skipped entries; idempotent via ChromaDB upsert semantics
- `tests/test_seed_script.py` — tests for seed script validation logic

**Depends on**: Iterations 1, 2, 6

**Rollback**: If the seed script has been run and the ChromaDB collection needs to be reset, delete the directory at `settings.chroma_persist_dir` (default: `data/chroma/`). Re-running the seed script recreates the collection from scratch.

**Done criteria**:
- [ ] Running against a fresh ChromaDB instance prints a count of `N >= 10` inserted entries (US-011 AC-001, AC-003)
- [ ] Running a second time produces zero new insertions (US-011 AC-002 — idempotent upsert)
- [ ] The 10–15 trios collectively cover all five `thelook_ecommerce` tables (`orders`, `order_items`, `products`, `users`, plus joins)
- [ ] Every SQL in the seed data passes `validate_sql` without raising (US-011 AC-004)
- [ ] A seed trio with a non-SELECT SQL is skipped with a printed warning and does not raise an unhandled exception (US-011 AC-004)
- [ ] `pytest tests/test_seed_script.py` passes

**Tests**: `tests/test_seed_script.py` — mocks ChromaDB client; validates that every seed trio's SQL passes `validate_sql`; asserts invalid-SQL entry is skipped; asserts upsert is called with correct document structure including `source: "seed"`

**Effort**: M

---

### Iteration 15: End-to-End Smoke Test and Requirements Traceability

**Goal**: Five scenario-based integration tests cover the full pipeline using `MockBigQueryClient` and mocked Gemini, and a traceability test asserts that every MUST acceptance criterion maps to at least one passing test.

**Files**:
- `tests/test_e2e.py` — five scenario tests (Scenarios A–E)
- `tests/test_requirements_traceability.py` — asserts the traceability matrix; fails if any MUST AC is unmapped to a named test function

**Depends on**: Iterations 1–14

**Done criteria**:

**Scenario A — RAG hit happy path**:
- [ ] Given a seeded ChromaDB (mocked, similarity=0.95) and `MockBigQueryClient`, when a matching question is submitted, `answer` is non-empty, `rag_hit=True`, `status="success"`, and the JSONL log contains `"rag_hit": true` (US-001 AC-003, US-007 AC-001, US-009 AC-001)

**Scenario B — RAG miss with SQL generation**:
- [ ] Given no ChromaDB hit, when a valid business question is submitted, mocked Gemini is called for SQL generation, the query runs against `MockBigQueryClient`, PII columns are absent from the Gemini synthesis call, an answer is returned, and ChromaDB upsert is called (US-001 AC-004, US-003 AC-003, US-007 AC-001)

**Scenario C — Delete confirmation round-trip**:
- [ ] Given a saved report, when `/delete N` causes the graph to pause and the user resumes with `YES`, the report is deleted from SQLite and the log shows `status="success"` (US-005 AC-002)
- [ ] Given a saved report, when `/delete N` causes the graph to pause and the user resumes with `no`, the report is NOT deleted and the log shows `status="cancelled"` (US-005 AC-003)

**Scenario D — All-PII guard**:
- [ ] Given `MockBigQueryClient` returns a row containing only PII columns, when `mask_pii` runs and raises `AllPIIError`, then `answer` contains `"Query returned only personal data, which cannot be displayed."` and `status="out_of_scope"` (US-003 AC-005)

**Scenario E — Retry-exhausted failure**:
- [ ] Given `MockBigQueryClient` raises `BQExecutionError` on both attempts, `status="failed"`, `answer` contains the user-facing retry error, and the JSONL log shows `retry_count=2` (US-006 AC-003, US-006 AC-005)

**Scenario F — Out-of-scope question**:
- [ ] Given a question with no business-data keywords (e.g., "What is the weather in London?"), when the `rag_lookup` node's intent check runs, then `status="out_of_scope"`, `answer` contains a clear scope-error message, the graph routes directly to `log_session` without calling Gemini or BigQuery, and the JSONL log shows `"status": "out_of_scope"` (US-001 AC-005)

**Requirements traceability matrix**:

| User Story | MUST ACs | Covered by Iteration(s) |
|---|---|---|
| US-001 (Natural Language Query) | AC-001 through AC-006 | 9 (AC-005 out-of-scope), 11, 13, 15 |
| US-002 (SQL Safety Validation) | AC-001 through AC-006 | 2, 10, 11 |
| US-003 (PII Masking) | AC-001 through AC-005 | 3, 10, 11, 15 |
| US-004 (Report Save and View) | AC-001 through AC-006 | 5, 10, 13 |
| US-005 (Delete with Confirmation) | AC-001 through AC-005 | 5, 10, 12, 13, 15 |
| US-006 (SQL Self-Correction) | AC-001 through AC-005 | 9, 11, 15 |
| US-007 (Save to ChromaDB) | AC-001 through AC-004 | 6, 11, 14, 15 |
| US-008 (Rate Limit Backoff) | AC-001 through AC-004 | 8 |
| US-009 (Observability Logging) | AC-001 through AC-005 | 7, 9, 11, 15 |
| US-011 (Seed Golden Bucket) | AC-001 through AC-004 | 14 |
| US-012 (CLI Navigation) | AC-001 through AC-003 | 13 |

- [ ] `pytest tests/ --cov=app --cov-fail-under=80` passes
- [ ] No `GEMINI_API_KEY` or raw question text appears in any file under `logs/` after the test run
- [ ] `python -m app.cli` with scripted `/quit` input exits with code 0

**Tests**: `tests/test_e2e.py` (five scenarios), `tests/test_requirements_traceability.py` (traceability assertions)

**Effort**: L

---

## Summary Table

| # | Name | Effort | Depends on | Parallel with |
|---|---|---|---|---|
| 1 | Project Scaffold | S | none | — |
| 2 | SQL Validator | M | 1 | 3, 4, 5, 6, 7, 8 |
| 3 | PII Masker | S | 1 | 2, 4, 5, 6, 7, 8 |
| 4 | BQ Client + Mock | M | 1 | 2, 3, 5, 6, 7, 8 |
| 5 | SQLite Models + CRUD | M | 1 | 2, 3, 4, 6, 7, 8 |
| 6 | ChromaDB Retriever | M | 1 | 2, 3, 4, 5, 7, 8 |
| 7 | Observability Logger | S | 1 | 2, 3, 4, 5, 6, 8 |
| 8 | Gemini LLM Client | M | 1 | 2, 3, 4, 5, 6, 7 |
| 9 | LangGraph State + Skeleton | M | 2–8 | — |
| 10 | Agent Tools | M | 2, 3, 4, 5, 6 | — |
| 11 | Full Agent Graph with LLM | L | 8, 9, 10 | — |
| 12 | Delete Confirmation Flow | M | 9, 10, 11 | — |
| 13 | CLI Entry Point | M | 11, 12 | — |
| 14 | Golden Bucket Seed Script | M | 1, 2, 6 | can run after 1+2+6, before 15 |
| 15 | End-to-End Smoke Test | L | 1–14 | — |

**Total effort**: 3S + 10M + 2L. Single implementer: ~4–6 developer-weeks. Two implementers running parallel block (Iter 2–8): ~2–3 weeks.
