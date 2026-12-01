# Design Review: Retail Data Analysis Agent

**Reviewed by**: design-reviewer agent
**Date**: 2026-11-26
**Design doc**: docs/tech-design.md
**Requirements**: docs/requirements.md

---

## Verdict: BLOCKED

**Reason**: Three CRITICAL findings. Each independently blocks implementation.

---

## CRITICAL Issues (verdict → BLOCKED)

### CRIT-001: PII Column List in Design Does Not Match Requirements Contract

**Checklist item**: Security — PII column list in design matches requirements PII column list exactly

The requirements (Section 4 Security NFR and US-003 AC-001) define an exact PII column list of **16 names** and state: "This list is maintained in a single config constant; no scattered hardcoding." The design (Section 3 `masker.py` and Section 8) defines a **22-name** list, adding `postal_code`, `phone_number`, `dob`, `lat`, `lon`, `lng`.

This is a requirements contract violation in both directions:

1. **Expansion risk**: Columns that the requirements did not authorize for masking will be silently dropped. If a business question legitimately uses `city`, `state`, or `country` as grouping dimensions (e.g., "sales by state"), those columns are already in both lists — but `postal_code`, `dob`, `lat`, `lon`, `lng` being masked was never stakeholder-approved. If those columns appear in a valid aggregation query, the answer will silently lose data with no indication to the user.

2. **Contract drift**: The requirements specify the list as a contract, not a suggestion. The implementer cannot unilaterally expand it. If `postal_code` and `lat`/`lon` are genuinely needed in the PII list, that requires a requirements change with stakeholder sign-off — not a design-time addition.

**Required fix before proceeding**: Align the design's PII column list exactly to the requirements list, OR raise a formal requirements amendment and get stakeholder approval for the expanded list. The two documents must be identical on this point before implementation begins.

---

### CRIT-002: `SavedReport.sql_used` Is Non-Nullable in Design but Nullable in Requirements

**Checklist item**: Data Model Completeness — Every field relied on by an AC exists in the schema

Requirements Section 6 (SQLite `saved_reports` table) defines:

```
sql_used  TEXT  — "nullable if RAG hit was verbatim"
```

Design Section 4 (SQLAlchemy model) defines:

```python
sql_used: Mapped[str] = mapped_column(Text, nullable=False)
```

This is a direct schema contradiction. When a RAG hit is used verbatim (US-001 AC-003: "matched SQL template is used directly"), the `sql_generated` field in `AgentState` is populated from the cache — but the requirements explicitly anticipate that `sql_used` may be null in this case. If the implementer follows the design schema (nullable=False), any attempt to save a report from a verbatim RAG hit will either (a) crash with a SQLite constraint violation or (b) force the implementer to invent a workaround not described anywhere in the design.

US-004 AC-001 requires that `/save` stores "the SQL used" — which for a RAG hit may legitimately be the cached SQL from ChromaDB. If `rag_result["sql"]` is always populated on a hit, `sql_used` is never actually null and the requirements annotation is misleading. But the design does not clarify this, and the two documents contradict each other. An implementer following the requirements schema will produce a different database than an implementer following the design schema.

**Required fix**: Explicitly align the two documents. Either (a) make `sql_used` nullable in the design and explain how the RAG-hit SQL is sourced, or (b) update the requirements to state `sql_used TEXT NOT NULL` and document that the RAG-hit SQL is always stored. The current contradiction will produce divergent implementations.

---

### CRIT-003: US-008 (Gemini Rate Limit Backoff) Is a MUST Story with No Owning Module

**Checklist item**: Requirements Coverage — Every MUST user story maps to at least one node/tool in the design

US-008 is explicitly marked **Priority: MUST** and has four acceptance criteria covering exponential backoff, jitter, a 60-second cumulative ceiling, and a user-visible waiting indicator. The design handles it only in Section 9's error handling table (one row: "Gemini 429 rate limit → Exponential backoff: sleep 1s × 2^n × (1 ± 0.20 jitter); retry up to 60s"). No module in Section 3 is assigned ownership of this behavior:

- `app/agent/graph.py` description does not mention it.
- `generate_sql` node description does not mention a retry wrapper.
- `synthesize_answer` node description does not mention it.
- There is no `app/agent/gemini_client.py`, no retry decorator, no described wrapper around the `langchain-google-genai` calls.
- US-008 AC-002 requires a CLI spinner during the wait — the design's `cli.py` section does not describe any mechanism for the graph to signal "waiting for LLM" to the CLI.

A story this specific — with jitter percentages and a 60-second ceiling called out as named constants in `Settings` (`rate_limit_base_sleep`, `rate_limit_max_sleep`, `rate_limit_jitter_pct` are defined in `app/config.py`) — cannot be implemented reliably by an implementer who has only "see Section 9 table" as their specification. The retry and backoff logic must be assigned to a specific module with its own tool contract (input, output, error contract) or at minimum described as a decorator/wrapper on all Gemini calls, with the CLI signaling mechanism defined end-to-end.

**Required fix**: Add a described implementation location for Gemini rate-limit retry (e.g., a `GeminiClient` wrapper class in `app/agent/gemini_client.py`, or a `@retry_with_backoff` decorator, with explicit contract). Describe the CLI signaling path for the waiting indicator (how does the graph communicate "waiting" state to `cli.py` without blocking the event loop?).

---

## HIGH Issues (2 or more → BLOCKED; noted here as additional context — verdict already BLOCKED by CRITICALs)

### HIGH-001: Session Log File Path Contradicts Requirements

**Checklist item**: Missing Pieces — Session log file path matches requirements exactly

Requirements US-009 AC-004 specifies:
```
logs/session_<session_id>.jsonl
```

Design Section 3 (`observability/logger.py`) specifies:
```
data/logs/session_<session_id>.jsonl
```

These differ by the `data/` prefix. The requirements reference `logs/` as a top-level directory. The design puts logs inside `data/`. The `data/` directory is stated in `CLAUDE.md` as containing the SQLite DB and ChromaDB store (both gitignored). If `data/logs/` is also gitignored (the `.claudeignore` boundary covers `data/`), log files will be inaccessible to agents — which undermines the observability requirement. Even if not gitignored, the discrepancy means operators running `tail -f logs/session_*.jsonl` (the natural command for a file at `logs/`) will find nothing.

**Required fix**: Pick one path and make both documents match. If `data/logs/` is chosen, explicitly note that `data/logs/` is NOT in `.gitignore` (unlike the rest of `data/`).

---

### HIGH-002: `tables_used` Is Missing from `AgentState` but Required by `save_to_chromadb`

**Checklist item**: LangGraph State Consistency — All fields needed by nodes are present in `AgentState`

The `save_to_chromadb` node calls `upsert_golden_bucket(question, sql, report_summary, tables_used)`. The ChromaDB document schema (Section 4) requires `metadata.tables_used`. However, `tables_used` does not appear anywhere in the `AgentState` TypedDict definition (Section 4). No node is described as setting it.

Where does `save_to_chromadb` get `tables_used`? Possible sources: (a) parsed from `sql_generated` at node runtime, (b) returned by `execute_query` and stored in state, (c) derived from `rag_result` on cache hits. None of these is described. The node has an undocumented dependency on data that isn't in state. An implementer will either omit `tables_used` (making ChromaDB entries incomplete), parse it ad-hoc (fragile), or add a state field they invented — all without design guidance.

**Required fix**: Either add `tables_used: Optional[str]` to `AgentState` and describe which node sets it and how, or explicitly document that `save_to_chromadb` parses `tables_used` from `sql_generated` at write time (and what happens if parsing fails).

---

### HIGH-003: `/?` Alias for `/help` Is Silently Dropped

**Checklist item**: API/Tool Contract — Every slash command in US-012 has a corresponding handler

Requirements US-012 AC-001 explicitly requires: "when the Executive types `/help` **or `/?`**, then the system displays a formatted table." The design's architecture diagram (Section 2) lists only `/help` in `cli.py`'s command router. Section 3 (`app/cli.py`) does not mention `/?`. The command is not in the tool contracts (Section 5). There is no mention of `/?` anywhere in the design.

This is a MUST story AC dropped without acknowledgement. The requirements do not list `/?` in the out-of-scope section.

**Required fix**: Add `/?` as an alias for `/help` in the `cli.py` command router description, or add it to the out-of-scope section with explicit stakeholder sign-off.

---

## MEDIUM Issues (fix before implementation, does not block)

### MED-001: SQL Validation Forbidden Token List Expands Beyond Requirements Without Acknowledgement

Requirements US-002 AC-002 defines exactly 12 forbidden tokens: `INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `TRUNCATE`, `MERGE`, `CALL`, `EXECUTE`, `GRANT`, `REVOKE`.

Design Section 3 (validator.py step 5) adds `EXEC`, `ATTACH`, `DETACH` — none of which appear in the requirements. These additions are arguably defensively correct (`EXEC` is a SQL Server variant of `EXECUTE`; `ATTACH`/`DETACH` are SQLite-specific DDL). However, adding tokens not in the requirements without documentation means:

- The requirements AC-002 unit test will pass (all 12 required tokens are blocked).
- If a future analyst writes a query whose CTE or alias happens to include the string `ATTACH` as a word (edge case but possible), it will be rejected by the validator with no explanation in the design docs for why.

**Required fix**: Document the extended token list as a deliberate security hardening decision in `docs/decisions.md`, citing why `EXEC`/`ATTACH`/`DETACH` are added beyond requirements. The requirements should be updated to reference the design's authoritative list, not define a competing one.

---

### MED-002: `question_hash` Truncation in Logs Contradicts Requirements

Requirements Section 4 Observability table and US-009 AC-001 define `question_hash` as `string (SHA-256 hex)` — a full 64-character hex string. Open Question Q4's assumption specifies "SHA-256 of the normalized form."

Design Section 3 (logger.py) logs `sha256[:16]` — a 16-character truncation. This is a silent deviation. The implications:

1. The collision probability of a 16-character hex prefix is 1 in 2^64 ≈ negligible for small log volumes, but it is not SHA-256.
2. Any downstream log analysis tool that expects a 64-char SHA-256 for deduplication will silently produce false positives for truncated hashes under sufficient volume.
3. The requirements-specified field type is not honored.

**Required fix**: Either use the full 64-char hash as specified, or document the truncation decision explicitly (why 16 chars? privacy? storage?) and update the requirements field type description to match.

---

### MED-003: LangGraph Nodes Are Not Specified as `async def`

**Checklist item**: Stack-Specific — LangGraph nodes are `async def` (required for async graphs)

`app/cli.py` calls `asyncio.run()` and `.invoke()` / `.stream()`, which implies an async graph. LangGraph async graphs require nodes to be `async def` — synchronous node functions in an async graph cause the event loop to block. The design's Section 3 node table and Section 7 field semantics describe node behavior without ever specifying that nodes must be `async def`. The `generate_sql` and `synthesize_answer` nodes make network I/O calls (Gemini API) that must be awaited.

**Required fix**: Add an explicit statement in Section 3 (or Section 7) that all graph nodes are `async def` and that any I/O calls within nodes use `await`. Note whether `asyncio.run()` in `cli.py` wraps a single top-level coroutine (correct) or whether any node calls `asyncio.run()` internally (which would deadlock in an already-running event loop — CRIT if it does).

---

### MED-004: ChromaDB Metadata `source` Values Differ Between Requirements and Design

Requirements Section 6 (ChromaDB schema) defines `metadata.source` as: `"analyst_seed"` or `"auto_saved"`.

Design Section 4 (ChromaDB document schema) defines: `"seed"` or `"auto"`.

These are different string values for the same field. Any query filtering by `source == "analyst_seed"` (as a future Analyst curation tool would naturally write) will return zero results against a design-built ChromaDB instance. The seed script (Section 3: `scripts/seed_golden_bucket.py`) would write `"seed"` while the requirements spec says `"analyst_seed"`. An integration test asserting `metadata.source == "analyst_seed"` would fail.

**Required fix**: Align the `source` enum values across both documents. The requirements definition should be the authoritative source; the design must match it.

---

### MED-005: `run_sql` Tool Contract Performs PII Masking Internally — Contradicts Node Topology

Design Section 5 (`run_sql` tool contract) states: "PII guard: masker.py runs on rows BEFORE rows are returned to the graph node. `run_sql` never returns unmasked PII."

This contradicts the node topology in Section 3 and the architecture diagram (Section 2), which show `mask_pii` as a **separate LangGraph node** that runs after `execute_query`. If `run_sql` internally masks PII before returning to the graph, then the `mask_pii` node receives already-masked data and double-masks it (harmless but wasteful), or the `mask_pii` node is redundant and exists only as documentation theater.

More critically, `AgentState` holds both `bq_result` (described as "Raw rows from BigQuery (may contain PII)") and `masked_result`. If masking happens inside `run_sql`, then `bq_result` is never actually raw — it arrives already masked. This breaks the documented invariant in Section 7: "`bq_result` is never sent to Gemini." That invariant only matters if `bq_result` is actually raw; if `run_sql` pre-masks it, the invariant is vacuously true but misleads readers about where masking occurs.

**Required fix**: Decide the authoritative masking location and make it consistent everywhere. Option A (preferred): masking is in the `mask_pii` node only; `run_sql` returns raw rows; remove the PII guard statement from the `run_sql` contract. Option B: masking is inside `run_sql`; remove the `mask_pii` node from the graph and state its function is absorbed into `run_sql`. Both options are valid; the current state describes neither consistently.

---

### MED-006: Seed Script Has No Validation Contract for SQL Content (US-011 AC-004)

Requirements US-011 AC-004: "Given the seed data contains a trio where the SQL is a non-SELECT statement, when the seed script validates entries, then that trio is rejected and skipped with a warning."

Design Section 3 (`scripts/seed_golden_bucket.py`): "Reads 10–15 hardcoded Q→SQL→Report trios and upserts them to ChromaDB. Run once at setup. Idempotent via ChromaDB upsert semantics."

The design does not describe the seed script calling `validator.py` before upserting. US-011 AC-004 is a MUST story AC that requires the seed script to reject non-SELECT SQL. Without this, an analyst could seed a `DROP TABLE` as "SQL" and it would reach ChromaDB, circumventing the SQL validator on the RAG hit path (since cached SQL bypasses `generate_sql` and may bypass validation if the design's "defensive re-validation" on RAG hits is inconsistently applied).

**Required fix**: Explicitly state that `seed_golden_bucket.py` calls `bq/validator.py` on each trio's SQL before upserting, and add this to the script's description in Section 3.

---

## LOW Issues (notes, can fix autonomously)

### LOW-001: `requirements.txt` / `pyproject.toml` Not Mentioned as a Deliverable

**Checklist item**: Missing Pieces — `requirements.txt` or `pyproject.toml` mentioned

The design does not call out a dependencies file as a required deliverable. `app/config.py` implies `pydantic-settings`, Section 3 implies `langchain-google-genai`, `chromadb`, `sqlalchemy`, `rich`, `langgraph`, `google-cloud-bigquery` — but no manifest is described. The implementer must infer all dependencies.

**Suggested fix**: Add a brief dependencies manifest to Section 3 or as an appendix, listing the top-level packages and version constraints, particularly for `langgraph` (the interrupt() API changed between 0.1.x and 0.2.x — the design specifies 0.2+ semantics and an implementer using 0.1.x will get a broken interrupt).

---

### LOW-002: `.env.example` Is Not Called Out as a Deliverable

**Checklist item**: Missing Pieces — `.env.example` called out as a deliverable

Requirements Section 4 Security and `docs/requirements.md` Section 8 Definition of Done call out `.env.example`. The design's `app/config.py` section defines all `Settings` fields but never mentions `.env.example` as an artifact the implementer must ship. Easy to miss.

**Suggested fix**: Add `.env.example` to the list of files in the design's deliverables, with the required keys: `GEMINI_API_KEY`, `GCP_PROJECT_ID`.

---

### LOW-003: `AllPIIError` Routing Is Described in Section 8 but Not in the Graph Edge Table

The edge table in Section 3 (`app/agent/graph.py`) lists all routing paths but does not include `mask_pii → log_session (AllPIIError path)`. Section 8 and Section 10 (Edge Case 5) describe this path correctly, but it is absent from the canonical edge list. An implementer building the graph from the edge table alone will miss this branch.

**Suggested fix**: Add `mask_pii → log_session (AllPIIError raised)` as an explicit conditional edge in the Section 3 edge table.

---

### LOW-004: `BQExecutionError` Is Not Defined in Any Module

Section 5 (`run_sql` tool contract) and Section 9 (error table) reference `BQExecutionError` by name. Section 3 defines `SQLValidationError` in the context of `bq/validator.py`, but neither `bq/client.py` nor any other module is described as defining or raising `BQExecutionError`. An implementer adding `except BQExecutionError` has no described import path.

**Suggested fix**: Add `BQExecutionError` to the `app/bq/client.py` module description alongside `SQLValidationError`, noting both are importable from `app/bq/`.

---

### LOW-005: `handle_command` Appears Twice in the Graph (Before and After `confirm_delete`) with Different Responsibilities

The edge table shows `confirm_delete → handle_command (execute delete)` — meaning `handle_command` is both the entry point for all slash commands AND the execution point for confirmed deletions. This dual role is not described in the node responsibility table (Section 3), which defines `handle_command` only as a router. An implementer will not know whether to implement one `handle_command` node with internal branching or two separate nodes. The sequence diagram (Section 6) shows `handle_command → confirm_delete → handle_command`, which makes the double-entry pattern clear graphically but it is never explained in prose.

**Suggested fix**: Add a note in the `handle_command` node description: "On first entry, routes `/delete N` to `confirm_delete`. On second entry (after `confirmed=True`), executes `crud.delete_report()`. This is the same node function; the branch is controlled by `state['confirmed']` and `state['pending_delete_id']`."

---

### LOW-006: `out_of_scope` Status for All-PII Result Is Debatable

Section 9 (error table) assigns `status = "out_of_scope"` to the all-PII result edge case. Requirements US-009 AC-001 defines `status` as `"success" | "failed" | "out_of_scope"` with no explicit assignment for the all-PII case. Requirements US-003 AC-005 describes this as a masking outcome, not an out-of-scope question. Assigning `"out_of_scope"` to it conflates "question is not answerable from available tables" (US-001 AC-005) with "question is answerable but the result is entirely PII." These are different failure modes and may warrant different operational alerting (a spike in `"out_of_scope"` could mean the agent is miscategorizing valid business questions).

**Suggested fix**: Consider adding `"pii_blocked"` as a status value, or assign `"failed"` to the all-PII case with a distinct `reason` subfield. Alternatively, document explicitly why `"out_of_scope"` is correct for this case.

---

## Checklist Results

### 1. Requirements Coverage

| Item | Result | Evidence |
|---|---|---|
| Every MUST story maps to at least one node/tool | FAIL | US-008 (Gemini rate-limit backoff) is a MUST story with no owning module in Section 3. See CRIT-003. |
| Every MUST story AC is addressable by the design | FAIL | US-012 AC-001 (`/?` alias) is not addressed. US-011 AC-004 (seed script SQL validation) is not described. See HIGH-003, MED-006. |
| No MUST story silently dropped or moved to future work | PASS | All MUST stories appear in the design. US-008's behavior is described in Section 9 even though the implementation location is missing. |

### 2. Data Model Completeness

| Item | Result | Evidence |
|---|---|---|
| Every entity in requirements Section 6 appears in design | PASS | `golden_bucket`, `saved_reports`, `user_preferences` all present in Section 4. |
| Every field mentioned in requirements ACs exists in data model | FAIL | `tables_used` required by `save_to_chromadb` node is absent from `AgentState`. See HIGH-002. |
| No field relied on by an AC is missing from schema | FAIL | `SavedReport.sql_used` nullable=False in design vs nullable in requirements. See CRIT-002. |

### 3. API / Tool Contract Completeness

| Item | Result | Evidence |
|---|---|---|
| Every slash command in US-012 has a handler | FAIL | `/?` alias for `/help` has no handler. `/quit`/`/exit` are described in `cli.py` prose ("Handles KeyboardInterrupt") but not as explicit command-router entries. See HIGH-003. |
| Every tool has explicit input, output, AND error contract | PASS | Section 5 provides input/output/error for all 6 described tools. |
| `interrupt()` flow described end-to-end | PASS | Section 7 provides a complete end-to-end description: fires → state serialized → CLI reads prompt → user responds → `Command(resume=...)` → graph resumes → edge routes on `confirmed`. Delete sequence diagram confirms. |

### 4. Security

| Item | Result | Evidence |
|---|---|---|
| PII column list in design matches requirements exactly | FAIL | Design has 22 columns; requirements has 16. Six columns added without authorization. See CRIT-001. |
| SQL validation covers all mutation tokens in US-002 AC-002 | PASS | All 12 required tokens are present. Design adds 3 more (not a coverage gap, but an undocumented expansion). |
| Comment bypass (US-002 AC-003) explicitly handled | PASS | Section 3 (validator.py) and Section 8 both describe `--` and `/* */` comment stripping as the first step before tokenization. |
| Deletion unreachable without interrupt() confirmation | PASS | Section 8 provides the topology proof: `crud.delete_report()` is inside a branch guarded by `state["confirmed"] and state["pending_delete_id"] is not None`. Section 7 confirms no other path exists. |
| No PII in logs, ChromaDB entries, or error messages per design | PASS | Logs store `question_hash` only. ChromaDB receives `masked_result`. Error messages use IDs and status codes, not row data. |

### 5. Error Handling Completeness

| Item | Result | Evidence |
|---|---|---|
| Every error mode in requirements has a handling strategy | PASS | Section 9 error table covers all requirements-specified modes: BQ error, SQL validation failure, ChromaDB failure, Gemini 429, all-PII result, empty input. |
| Self-correction retry count bounded by named constant | PASS | `Settings.sql_max_retries = 2` defined in `app/config.py`. Not a magic number. |
| ChromaDB write failure is non-fatal | PASS | Section 3 (`upsert_golden_bucket`): "non-fatal: logs WARN on ChromaDB error, does not raise." Section 9 confirms. |
| Logging failure is non-fatal | PASS | Section 9: "failure is printed to stderr and the question-answer cycle continues normally." |
| All-PII result edge case handled | PASS | Section 10 Edge Case 5 and Section 8 both describe `AllPIIError` and the resulting user message. |

### 6. LangGraph State Consistency

| Item | Result | Evidence |
|---|---|---|
| All fields needed by nodes present in `AgentState` | FAIL | `tables_used` needed by `save_to_chromadb` is absent. See HIGH-002. |
| No node reads a field set by a later node | PASS | Field lifecycle table in Section 7 shows correct ordering: `rag_lookup` sets `rag_hit`/`rag_result` → `generate_sql` sets `sql_generated` → `validate_sql` reads `sql_generated` → `execute_query` sets `bq_result` → `mask_pii` sets `masked_result` → `synthesize_answer` sets `answer`. No ordering violations detected. |
| `interrupt()` uses `AgentState` fields correctly | PASS | `pending_delete_id` and `confirmed` are both in `AgentState`. Resume path sets `confirmed` via `confirm_delete` node before edge routing reads it. |
| `sql_attempts` initialized and bounded | PASS | Section 7: "starts at 0; max 2." `Settings.sql_max_retries = 2` is the named constant. |

### 7. MockBigQueryClient Swap

| Item | Result | Evidence |
|---|---|---|
| Clear ABC that both Mock and Real implement | PASS | Section 3 defines `BigQueryClient(ABC)` with `.run_query(sql: str) -> list[dict]`. Both `MockBigQueryClient` and `RealBigQueryClient` extend it. |
| No node directly instantiates the client | PASS | Section 3: "passed into graph construction: `build_graph(bq_client=MockBigQueryClient())`." Tools receive it via closures/partial application. |
| Swap described as mechanical | PASS | "Swapping to real BigQuery is `build_graph(bq_client=RealBigQueryClient(project=settings.gcp_project_id))`." One-line change at composition root. |

### 8. Testability

| Item | Result | Evidence |
|---|---|---|
| PII masker is a pure function | PASS | Section 3: "Never mutates the input; always returns a new list." No I/O. Raises `AllPIIError` (a pure exception, no side effects). |
| SQL validator is a pure function | PASS | Section 3 describes `validator.py` as a series of regex/token operations returning a string or raising `SQLValidationError`. No I/O. |
| Deletion confirmation testable via `Command(resume=...)` | PASS | Section 7 explicitly states this: "It also makes the confirmation testable without terminal mocking." The `Command(resume=user_input)` API is described. |

### 9. Missing Pieces

| Item | Result | Evidence |
|---|---|---|
| `seed_golden_bucket.py` described with enough detail | PARTIAL | Section 3 describes purpose, invocation, and idempotency. Missing: SQL validation call (see MED-006), and the structure of the hardcoded trios is not shown. |
| 10–15 seed trios planned | PASS | Section 3: "Reads 10–15 hardcoded Q→SQL→Report trios." Count matches requirements US-011 AC-001. |
| `.env.example` called out as deliverable | FAIL | Not mentioned in design. Requirements Definition of Done mentions it. See LOW-002. |
| `requirements.txt` or `pyproject.toml` mentioned | FAIL | Absent from design. See LOW-001. |
| Session log file path matches requirements exactly | FAIL | `data/logs/session_<id>.jsonl` (design) vs `logs/session_<id>.jsonl` (requirements). See HIGH-001. |

### 10. Stack-Specific Red Flags

| Item | Result | Evidence |
|---|---|---|
| No `asyncio.run()` inside already-async context | PASS | `asyncio.run()` is in `cli.py` only (the top-level entry point). No node is described as calling it internally. |
| LangGraph nodes are `async def` | FAIL | Never stated. All nodes make I/O calls (Gemini, ChromaDB, SQLite, BigQuery). An implementer following the design could write sync node functions and block the event loop on every Gemini call. See MED-003. |
| ChromaDB `PersistentClient` path comes from settings | PASS | `Settings.chroma_persist_dir = "data/chroma"`. Section 3 wraps a persistent ChromaDB collection (implied to use `settings.chroma_persist_dir`). No hardcoded path in design prose. |
| Gemini API key comes from settings | PASS | `Settings.gemini_api_key` is the only defined location. The design explicitly says "Never call `os.environ` directly." |
| No `print()` for structured data | PASS | Section 3 (`app/cli.py`): "Uses `rich.Console` for all output — no bare `print()`." Seed script is described as printing a count to stdout, which is acceptable for an offline script. |

---

## What Looks Good

1. **The interrupt() confirmation design is production-quality.** Section 7 provides a complete, correct end-to-end description of the LangGraph interrupt/resume cycle — including state serialization, the `Command(resume=...)` resumption API, Ctrl+C handling, and an explicit topology proof that deletion is unreachable without confirmation. This is exactly the level of rigor needed for a safety-critical flow and will enable clean implementation.

2. **The BigQueryClient ABC injection pattern is clean and complete.** The design correctly identifies the ABC contract, shows both implementations, and reduces the mock-to-real swap to a single constructor argument at composition root. No business logic node will ever need to know which client is active. This is the right design for a system that will evolve from MockBigQueryClient to real BigQuery.

3. **`app/config.py` centralizes all tunable constants correctly.** Rate-limit parameters, retry counts, similarity thresholds, model names, and paths are all in one `Settings` class with no magic numbers scattered through the codebase. The design explicitly prohibits `os.environ` calls in business logic. This will make the system easy to tune without code changes.

4. **The PII masking placement in the node topology is architecturally sound.** Placing `mask_pii` as an unconditional node between `execute_query` and `synthesize_answer` — with `masked_result` as the only state field that flows forward — means there is no code path in which unmasked data reaches Gemini. The design correctly maintains this invariant in the state field semantics table. (The contradiction with `run_sql`'s internal masking claim, MED-005, should be resolved — but the topology itself is correct.)

5. **Error handling coverage in Section 9 is comprehensive and explicitly non-fatal where requirements demand it.** ChromaDB write failures, logging failures, all-PII results, empty SQL, non-existent report IDs, Gemini non-429 errors, and BigQuery empty results each have distinct entries with explicit status codes and user-facing messages. This level of detail is unusual in a first-pass design and will prevent an implementer from inventing error messages that don't match the requirements.

---

## Re-Review (2026-11-26)

**Re-reviewer**: senior staff engineer
**Scope**: Targeted verification of 6 fixes applied after initial BLOCKED verdict. Quick pass for regressions.

### Fix Verification

| ID | Description | Result | Evidence |
|---|---|---|---|
| CRIT-001 | PII column list reverted to exactly 16 requirements-specified columns | VERIFIED | Section 3 (`masker.py`) and Section 8 both list the identical 16-column set: `email, first_name, last_name, full_name, name, street_address, city, state, country, zip, phone, gender, age, date_of_birth, latitude, longitude`. Matches requirements contract. |
| CRIT-002 | `sql_used` made nullable with comment | VERIFIED | `SavedReport.sql_used: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # nullable: None for RAG-verbatim hits` — both the type annotation and the SQLAlchemy kwarg are correct. |
| CRIT-003 | New `app/llm/gemini.py` module added with rate-limit backoff | VERIFIED | Section 3 contains a full `app/llm/gemini.py` entry covering `ResourceExhausted` handling, exponential backoff formula, cumulative ceiling via `rate_limit_max_sleep`, jitter, `GeminiUnavailableError`, CLI spinner signaling, and the constraint that no node calls `ChatGoogleGenerativeAI` directly. The three supporting `Settings` fields (`rate_limit_base_sleep`, `rate_limit_max_sleep`, `rate_limit_jitter_pct`) are present in `app/config.py`. |
| HIGH-001 | Log path changed from `data/logs/` to `logs/` | VERIFIED | Section 3 (`observability/logger.py`) now states `logs/session_<session_id>.jsonl`. `Settings.log_dir = "logs"`. Consistent across both locations. |
| HIGH-002 | `tables_used` added to `AgentState` | VERIFIED | `tables_used: Optional[str]` is present in the `AgentState` TypedDict with a note that it is set by `execute_query` and read by `save_to_chromadb`. Section 7 field-semantics table also reflects it. |
| HIGH-003 | `/?` alias added to `cli.py` description | VERIFIED | Section 3 (`app/cli.py`) now explicitly lists `/?` as an alias for `/help` in the supported-commands list. |

### New Issues Introduced

None. Specific checks performed:

- `app/llm/gemini.py` backoff parameters all reference `settings.*` — no new magic numbers.
- The CLI spinner mechanism is described as a callback/state flag, consistent with the existing async model; no blocking call introduced.
- `tables_used` field lifecycle (set by `execute_query`, read by `save_to_chromadb`) is internally consistent with the node ordering already established in the edge table.
- The 3 new `Settings` fields follow the established config pattern and are named consistently with the existing field naming style.

### Final Verdict: READY

All 6 CRITICAL/HIGH findings are correctly resolved. No regressions detected. Existing MEDIUM and LOW findings from the initial review are unchanged and do not block implementation. The design is cleared for handoff to the implementer.
