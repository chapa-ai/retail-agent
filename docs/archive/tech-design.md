# Technical Design: Retail Data Analysis Agent

**Version**: 1.0
**Date**: 2026-11-26
**Status**: Accepted
**Authors**: Architecture Team

---

## 1. Problem Recap

Retail executives need fast, accurate answers from e-commerce data without writing SQL or waiting for a data analyst. This system delivers a CLI-based AI agent that accepts natural language questions, looks up proven query patterns from a Golden Bucket (ChromaDB), generates validated SELECT-only SQL against BigQuery's `thelook_ecommerce` dataset, strips PII before any data reaches the LLM, and returns a synthesized plain-language answer — all within a 30-second p95 latency budget. The agent persists successful Q→SQL→Report trios back to the Golden Bucket so retrieval quality improves over time. Users can save, list, view, and delete reports from a local SQLite store; deletions are gated behind an explicit LangGraph `interrupt()` confirmation to prevent accidental data loss. In v1 BigQuery is mocked for deterministic development; swapping in the real client is a one-line dependency injection change.

---

## 2. Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────────┐
│                            CLI User (Terminal)                          │
└─────────────────────────┬───────────────────────────────────────────────┘
                          │  rich prompt / response
                          ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                        app/cli.py  (CLI Entry Point)                    │
│   • rich Console, command router (/save /list /view /delete /help)      │
│   • asyncio.run() → invokes LangGraph compiled graph                    │
└─────────────────────────┬───────────────────────────────────────────────┘
                          │  LangGraph .invoke() / .stream()
                          ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                   app/agent/graph.py  (LangGraph StateGraph)            │
│                                                                         │
│   ┌─────────────┐    ┌──────────────┐    ┌──────────────────────────┐  │
│   │ rag_lookup  │───▶│ generate_sql │───▶│     validate_sql         │  │
│   └─────────────┘    └──────────────┘    └──────────┬───────────────┘  │
│          │  (hit)                                    │                  │
│          └───────────────────────────────────────────┘                  │
│                                                       │                  │
│                                          ┌────────────▼───────────────┐ │
│                                          │      execute_query          │ │
│                                          └────────────┬───────────────┘ │
│                                                       │                  │
│                                          ┌────────────▼───────────────┐ │
│                                          │        mask_pii             │ │
│                                          └────────────┬───────────────┘ │
│                                                       │                  │
│                                          ┌────────────▼───────────────┐ │
│                                          │    synthesize_answer        │ │
│                                          └────────────┬───────────────┘ │
│                                                       │                  │
│                              ┌────────────────────────┴──────────────┐  │
│                              │          save_to_chromadb              │  │
│                              └────────────────────────┬──────────────┘  │
│                                                       │                  │
│                              ┌────────────────────────┴──────────────┐  │
│                              │            log_session                  │  │
│                              └────────────────────────────────────────┘  │
│                                                                         │
│   ┌──────────────────────────────────────────────────────────────────┐  │
│   │  handle_command (/save /list /view /delete)                       │  │
│   │       │                                                           │  │
│   │       └─(/delete)──▶ confirm_delete (interrupt node)             │  │
│   └──────────────────────────────────────────────────────────────────┘  │
└──────────┬────────────────────────────────────────────────────────────--┘
           │                        │                    │
           │ langchain-google-genai │ chromadb           │ sqlite3 / SQLAlchemy
           ▼                        ▼                    ▼
┌──────────────────┐   ┌────────────────────┐   ┌──────────────────────┐
│  Google Gemini   │   │     ChromaDB        │   │       SQLite         │
│  (LLM + Embeds)  │   │  (Golden Bucket)    │   │  saved_reports       │
│  gemini-2.0-flash│   │  cosine similarity  │   │  user_preferences    │
└──────────────────┘   └────────────────────┘   └──────────────────────┘
           │
           │ ABC dependency injection
           ▼
┌──────────────────────────────────────────────────────────────────────┐
│                   app/bq/client.py                                    │
│                                                                       │
│   BigQueryClient (ABC)                                                │
│          │                                                            │
│          ├──▶ MockBigQueryClient  ◀── ACTIVE IN V1 (fixture data)    │
│          │                                                            │
│          └──▶ RealBigQueryClient  ◀── STUB (swap in for production)  │
│                   │                                                   │
│                   └──▶ google-cloud-bigquery SDK                      │
│                              │                                        │
│                              ▼                                        │
│               bigquery-public-data.thelook_ecommerce                 │
│               (orders, order_items, products, users)                  │
└──────────────────────────────────────────────────────────────────────┘
           │
           │ JSONL writes
           ▼
┌──────────────────────┐
│  app/observability/  │
│  logger.py           │
│  session_<id>.jsonl  │
└──────────────────────┘
```

**Key architectural decisions encoded in this diagram**:

- The CLI layer is intentionally thin — it only handles I/O and routes to the graph. A future FastAPI wrapper would replace `cli.py` only.
- `BigQueryClient` ABC makes the mock/real swap a constructor argument, not scattered conditionals.
- PII masking (`mask_pii` node) lives between `execute_query` and `synthesize_answer` — data never reaches Gemini unmasked.
- `save_to_chromadb` runs after `synthesize_answer` so only complete, successful trios are written.

---

## 3. Module Breakdown

### `app/agent/graph.py` — LangGraph StateGraph

Defines the compiled `StateGraph` over `AgentState`. Owns all node registrations, edge declarations, and conditional routing functions. Exports a single `compiled_graph` object that `cli.py` calls.

**All nodes**:

| Node | Responsibility |
|---|---|
| `rag_lookup` | Calls `query_golden_bucket` tool; sets `rag_hit`, `rag_result`, and optionally pre-populates `sql_generated` on a hit above the 0.90 cosine threshold |
| `generate_sql` | Calls Gemini with question + schema context; populates `sql_generated`; increments `sql_attempts` |
| `validate_sql` | Calls `bq/validator.py`; rejects non-SELECT SQL, strips comments, enforces LIMIT 1000 |
| `execute_query` | Calls the injected `BigQueryClient`; populates `bq_result`; on BQ error routes back to `generate_sql` if `sql_attempts < 2` |
| `mask_pii` | Calls `bq/masker.py` on `bq_result`; populates `masked_result` |
| `synthesize_answer` | Calls Gemini with question + `masked_result`; populates `answer` |
| `save_to_chromadb` | Calls `upsert_golden_bucket` with the successful trio; non-fatal on failure |
| `handle_command` | Routes `/save`, `/list`, `/view`, `/delete` to the appropriate CRUD tool; `/delete` routes to `confirm_delete` |
| `confirm_delete` | LangGraph `interrupt()` node; execution pauses here, state is serialized; resumes when the caller supplies the confirmation value |
| `log_session` | Calls `observability/logger.py`; writes JSONL record; always runs (terminal node on all paths) |

**All edges**:

```
START
  │
  ├──(command detected: /save, /list, /view, /delete)──▶ handle_command
  │                                                             │
  │                                                   (/delete only)
  │                                                             ▼
  │                                                      confirm_delete
  │                                                      (interrupt here)
  │                                                             │
  │                                              (input == "YES")──▶ handle_command (execute delete)
  │                                              (input != "YES")──▶ log_session (cancel path)
  │
  └──(natural language question)──▶ rag_lookup
                                          │
                     (rag_hit == True, similarity >= 0.90)──▶ execute_query
                     (rag_hit == False)──▶ generate_sql
                                                │
                                          validate_sql
                                                │
                              (valid)──▶ execute_query
                              (invalid, attempts < 2)──▶ generate_sql  (retry loop)
                              (invalid, attempts == 2)──▶ log_session   (fail path)
                                                │
                                          (BQ error, attempts < 2)──▶ generate_sql
                                          (BQ error, attempts == 2)──▶ log_session
                                          (BQ success)──▶ mask_pii
                                                               │
                                                         synthesize_answer
                                                               │
                                                         save_to_chromadb
                                                               │
                                                           log_session
                                                               │
                                                             END
```

### `app/agent/state.py` — AgentState TypedDict

Defines the single shared state object threaded through all graph nodes. See Section 4 for the full class definition.

### `app/agent/tools.py` — LangChain @tool functions

All tools that nodes may invoke. Decorated with `@tool` for LangChain compatibility. Tools are injected with their dependencies (BigQuery client, ChromaDB client, SQLite session) at graph construction time via closures or partial application — not via global singletons.

### `app/bq/client.py` — BigQuery Client ABC + Implementations

```
BigQueryClient (ABC)
    .run_query(sql: str) -> list[dict]

MockBigQueryClient(BigQueryClient)
    — reads from fixtures/bq_fixtures.json
    — keyword-matches query to return relevant fixture

RealBigQueryClient(BigQueryClient)   [stub in v1]
    — wraps google.cloud.bigquery.Client
    — enforces read-only credentials
    — connection pooling config
```

The active client is passed into graph construction: `build_graph(bq_client=MockBigQueryClient())`. Swapping to real BigQuery is `build_graph(bq_client=RealBigQueryClient(project=settings.gcp_project_id))`.

### `app/bq/validator.py` — SQL Validator

Validates all LLM-generated SQL before execution. Steps in order:

1. Strip `--` single-line comments (remove everything from `--` to end of line).
2. Strip `/* */` block comments (regex across newlines).
3. Tokenize the cleaned SQL.
4. Assert first meaningful token is `SELECT` (case-insensitive). Reject anything else.
5. Reject presence of any of: `INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `TRUNCATE`, `MERGE`, `EXECUTE`, `EXEC`, `CALL`, `GRANT`, `REVOKE`, `ATTACH`, `DETACH`.
6. If no `LIMIT` clause present, append `LIMIT 1000`.
7. Return the cleaned, safe SQL string or raise `SQLValidationError`.

### `app/bq/masker.py` — PII Masker

Receives `list[dict]` rows from BigQuery. For each row, iterates keys case-insensitively against the PII column list. Replaces matched values with `"[REDACTED]"`. Returns cleaned rows. Never mutates the input; always returns a new list.

**PII columns masked** (case-insensitive match — exact list from requirements contract):
`email`, `first_name`, `last_name`, `full_name`, `name`, `street_address`, `city`, `state`, `country`, `zip`, `phone`, `gender`, `age`, `date_of_birth`, `latitude`, `longitude`

If ALL columns in a row are PII columns, `masker.py` raises `AllPIIError` which the graph routes to a safe user message.

### `app/rag/retriever.py` — ChromaDB Golden Bucket

Wraps a persistent ChromaDB `EmbeddingFunction` collection named `golden_bucket`.

```
query_golden_bucket(question: str) -> GoldenBucketResult
    — embeds question via text-embedding-004
    — queries collection, n_results=1
    — if distance <= 0.10 (cosine distance, equiv. to >= 0.90 similarity): hit
    — returns {hit, sql, report_summary, similarity}

upsert_golden_bucket(question, sql, report_summary, tables_used) -> None
    — embeds question
    — upserts document with metadata
    — non-fatal: logs WARN on ChromaDB error, does not raise
```

Cold start (empty collection): `query_golden_bucket` returns `{hit: False, similarity: 0.0}`. Normal miss path proceeds.

### `app/reports/models.py` — SQLAlchemy Models

`SavedReport` and `UserPreference` mapped to SQLite. See Section 4 for class definitions.

### `app/reports/crud.py` — CRUD Operations

```
save_report(session, name, question, sql, answer) -> SavedReport
list_reports(session) -> list[SavedReport]
get_report(session, id) -> SavedReport | None
delete_report(session, id) -> bool
get_preference(session, key) -> str | None
set_preference(session, key, value) -> None
```

All functions accept an injected SQLAlchemy `Session`. No global session object.

### `app/observability/logger.py` — Structured Logger

Writes one JSONL line per agent cycle to `logs/session_<session_id>.jsonl`. Schema:

```json
{
  "session_id": "uuid4",
  "timestamp_utc": "ISO-8601",
  "question_hash": "sha256[:16]",
  "rag_hit": true,
  "sql_generated": "SELECT ...",
  "retry_count": 0,
  "bq_rows_returned": 42,
  "latency_ms": 1240,
  "status": "success"
}
```

Question text is never logged — only its hash — to avoid PII leakage in log files.

### `app/config.py` — Settings

`pydantic-settings` `BaseSettings` subclass. Reads from `.env`. Exported as a module-level `settings` singleton. Never call `os.environ` directly in business logic — always use `settings.<field>`.

```python
class Settings(BaseSettings):
    gemini_api_key: str
    gcp_project_id: str = "bigquery-public-data"
    chroma_persist_dir: str = "data/chroma"
    sqlite_db_path: str = "data/retail_agent.db"
    log_dir: str = "logs"
    rag_similarity_threshold: float = 0.90
    sql_max_retries: int = 2
    sql_default_limit: int = 1000
    gemini_model: str = "gemini-2.0-flash"
    embedding_model: str = "models/text-embedding-004"
    rate_limit_base_sleep: float = 1.0
    rate_limit_max_sleep: float = 60.0
    rate_limit_jitter_pct: float = 0.20

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")
```

### `app/cli.py` — CLI Entry Point

- Uses `rich.Console` for all output — no bare `print()`.
- Main loop: `while True` → reads user input → detects commands (`/` prefix) or question → invokes graph.
- Supported commands: `/help`, `/?` (alias for /help), `/save <name>`, `/list`, `/view <id>`, `/delete <id>`, `/set <key> <value>`, `/prefs`, `/quit`, `/exit`.
- For `interrupt()` nodes, the CLI reads a follow-up confirmation from the user and resumes the graph with the supplied value.
- Handles `KeyboardInterrupt` gracefully (prints farewell, exits clean).
- Has zero business logic — it only marshals I/O.

### `app/llm/gemini.py` — Gemini Client with Rate-Limit Backoff

Owns all Gemini API calls for the agent (both LLM and embedding calls). Wraps `langchain_google_genai.ChatGoogleGenerativeAI` with retry logic for `google.api_core.exceptions.ResourceExhausted` (HTTP 429).

**Backoff behaviour** (US-008):
- On `ResourceExhausted`, sleep `base × 2^attempt × (1 ± jitter)` where `base = settings.rate_limit_base_sleep` (default 1.0s), `jitter = settings.rate_limit_jitter_pct` (default ±20%).
- Track cumulative sleep time. If cumulative sleep exceeds `settings.rate_limit_max_sleep` (default 60s), stop retrying and raise `GeminiUnavailableError`.
- During each sleep period, signal the CLI via a callback or state flag so the CLI can display a `rich` spinner: `"Waiting for LLM availability..."` (US-008 AC-002).
- Non-429 errors are re-raised immediately without backoff (US-008 AC-004).

This module is the single point of LLM interaction; no node or tool calls `ChatGoogleGenerativeAI` directly.

### `scripts/seed_golden_bucket.py` — Offline Seeding Script

Standalone script (not part of `app/`). Reads 10–15 hardcoded Q→SQL→Report trios and upserts them to ChromaDB. Run once at setup: `python scripts/seed_golden_bucket.py`. Idempotent via ChromaDB upsert semantics.

---

## 4. Data Model

### LangGraph State

```python
import operator
from typing import Annotated, Optional
from typing_extensions import TypedDict

class AgentState(TypedDict):
    # Conversation history (append-only via operator.add)
    messages: Annotated[list, operator.add]

    # Lifecycle
    session_id: str           # UUID4, assigned at graph entry, persists for the full CLI session
    start_time: float         # time.monotonic() snapshot at cycle entry; used to compute latency_ms

    # User input
    question: str             # Raw user input string (natural language question or empty if command)
    command: Optional[str]    # e.g. "/save", "/list", "/delete 3"; None for questions

    # RAG
    rag_hit: bool             # True if cosine similarity >= 0.90 threshold
    rag_result: Optional[dict]  # {"sql": str, "report_summary": str, "similarity": float} | None

    # SQL pipeline
    sql_generated: Optional[str]  # Current SQL string under construction/validation
    sql_attempts: int             # Count of generate_sql calls this cycle; max=2 before fail

    # BigQuery results
    bq_result: Optional[list[dict]]     # Raw rows from BigQuery (may contain PII)
    masked_result: Optional[list[dict]] # PII-masked rows; this is what Gemini sees

    # LLM output
    answer: Optional[str]     # Final synthesized answer string to display to user

    # Report deletion flow
    pending_delete_id: Optional[int]  # Set by handle_command for /delete N; cleared after confirm
    confirmed: bool                   # Set to True only when user types exact "YES" at interrupt

    # ChromaDB write metadata
    tables_used: Optional[str]  # comma-separated table names from SQL, set by execute_query, passed to save_to_chromadb

    # Outcome
    status: str  # "success" | "failed" | "out_of_scope" | "cancelled"
```

**Field lifecycle notes**:
- `sql_attempts` starts at `0`, incremented each time `generate_sql` node runs. Checked in the conditional edge after `execute_query` and `validate_sql`.
- `confirmed` starts `False`. The `confirm_delete` node calls `interrupt()`; the graph resumes with the caller-supplied value. The edge evaluates `confirmed` to route to delete or cancel.
- `masked_result` is the only form of BQ data that ever leaves the `mask_pii` node. `bq_result` is never passed to Gemini.
- `start_time` is never modified after being set at cycle entry; `log_session` computes `latency_ms = int((time.monotonic() - state["start_time"]) * 1000)`.

### SQLAlchemy Models (SQLite)

```python
from datetime import datetime
from sqlalchemy import String, Text, DateTime, Integer
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class SavedReport(Base):
    __tablename__ = "saved_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    sql_used: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # nullable: None for RAG-verbatim hits
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow
    )

class UserPreference(Base):
    __tablename__ = "user_preferences"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )
```

**Supported preference keys**: `default_period` (e.g. `"last_30_days"`), `verbosity` (`"brief"` | `"detailed"`).

### ChromaDB Document Schema

```python
# Document stored in golden_bucket collection
{
    "id": "sha256(question)[:16]",          # deterministic dedup key
    "document": "<question text>",           # embedded text
    "metadata": {
        "sql": "SELECT ...",
        "report_summary": "...",
        "tables_used": "orders,order_items", # comma-separated
        "created_at": "2026-11-26T00:00:00Z",
        "source": "auto"                     # "seed" | "auto"
    }
}
```

---

## 5. Tool Contract

### `query_golden_bucket`

```
Input:  {"question": str}
Output: {
    "hit": bool,
    "sql": str | None,
    "report_summary": str | None,
    "similarity": float          # 0.0–1.0; 0.0 when ChromaDB unreachable
}
Errors:
    ChromaDB unavailable → returns {"hit": false, "sql": null, "report_summary": null,
                                    "similarity": 0.0}; logs WARN; non-fatal
    Empty collection (cold start) → same as miss: {"hit": false, "similarity": 0.0}
```

### `run_sql`

```
Input:  {"sql": str}
Output: {"rows": list[dict], "row_count": int}
Errors:
    SQL validation fail → raises SQLValidationError; graph routes back to generate_sql
                          if sql_attempts < 2, else routes to log_session with status=failed
    BigQuery execution error → raises BQExecutionError; same retry routing
    All retries exhausted → state["answer"] = "Could not generate a working query for
                            this question. Please try rephrasing."
PII guard: masker.py runs on rows BEFORE rows are returned to the graph node.
           run_sql never returns unmasked PII.
```

### `save_report`

```
Input:  name: str, question: str, sql: str, answer: str
Output: "Report '<name>' saved with ID <id>."
Errors: SQLite error → "Could not save report. Please try again." (logged at ERROR)
```

### `list_reports`

```
Input:  (none)
Output: rich-formatted table string with columns: ID | Name | Question (truncated) | Date
        Empty: "No saved reports found."
Errors: SQLite error → neutral message (logged at ERROR)
```

### `view_report`

```
Input:  id: int
Output: Full report string: name, question, SQL, answer, created_at
Errors: ID not found → "Report <id> not found."
        SQLite error → neutral message
```

### `delete_report`

```
Input:  id: int
Behaviour: Sets state["pending_delete_id"] = id, routes to confirm_delete node.
           confirm_delete calls interrupt(); graph pauses.
           CLI prompts: "Type YES to confirm deletion of report <id>: "
           On "YES": delete executes, returns "Report <id> deleted."
           On anything else: returns "Deletion cancelled."
Errors: ID not found (detected before interrupt) → "Report <id> not found." (no interrupt fired)
```

### `set_preference`

```
Input:  key: str, value: str
Output: "Preference '<key>' set to '<value>'."
Errors: Invalid key → "Unknown preference key '<key>'. Valid keys: default_period, verbosity."
        SQLite error → neutral message
```

### `get_preferences`

```
Input:  (none)
Output: Formatted string of all current preferences. Defaults shown if unset.
Errors: SQLite error → neutral message
```

---

## 6. Sequence Diagrams

### Happy Path — RAG Hit

```
User          CLI           Graph          ChromaDB       BigQuery        Gemini         SQLite
 │             │              │                │              │              │               │
 │──question──▶│              │                │              │              │               │
 │             │──invoke()───▶│                │              │              │               │
 │             │              │──embed(q)──────▶              │              │               │
 │             │              │◀──similarity=0.95─────────────│              │               │
 │             │              │  [rag_lookup: HIT, sql=S]      │              │               │
 │             │              │                │              │              │               │
 │             │              │──run_sql(S)──────────────────▶│              │               │
 │             │              │◀──rows[raw]──────────────────│              │               │
 │             │              │                │              │              │               │
 │             │              │  [mask_pii: strip PII cols]    │              │               │
 │             │              │                │              │              │               │
 │             │              │──synthesize(q, masked_rows)───────────────▶│               │
 │             │              │◀──answer_text──────────────────────────────│               │
 │             │              │                │              │              │               │
 │             │              │──upsert(q,S,answer)──────────▶│              │               │
 │             │              │                │              │              │               │
 │             │              │  [log_session: write JSONL]    │              │               │
 │             │◀──answer────│              │                │              │               │
 │◀──display──│              │                │              │              │               │
```

### Happy Path — SQL Generation (RAG Miss)

```
User          CLI           Graph                        Gemini         BigQuery      ChromaDB
 │             │              │                              │              │              │
 │──question──▶│              │                              │              │              │
 │             │──invoke()───▶│                              │              │              │
 │             │              │──embed(q)────────────────────────────────────────────────▶│
 │             │              │◀──similarity=0.72 (miss)─────────────────────────────────│
 │             │              │  [rag_lookup: MISS]           │              │              │
 │             │              │                              │              │              │
 │             │              │──generate_sql(q, schema)────▶│              │              │
 │             │              │◀──sql_text───────────────────│              │              │
 │             │              │                              │              │              │
 │             │              │  [validate_sql: strip comments, check SELECT, add LIMIT]   │
 │             │              │                              │              │              │
 │             │              │──run_sql(validated_sql)──────────────────▶│              │
 │             │              │◀──rows[raw]──────────────────────────────│              │
 │             │              │                              │              │              │
 │             │              │  [mask_pii]                   │              │              │
 │             │              │──synthesize(q, masked)───────▶│              │              │
 │             │              │◀──answer─────────────────────│              │              │
 │             │              │──upsert(trio)──────────────────────────────────────────▶│
 │             │              │  [log_session]                │              │              │
 │             │◀──answer────│                              │              │              │
 │◀──display──│              │                              │              │              │
```

### SQL Retry Path

```
Graph                    Gemini            BigQuery
  │                         │                  │
  │──generate_sql()────────▶│                  │   attempt 1 (sql_attempts=1)
  │◀──sql_v1────────────────│                  │
  │  [validate_sql: OK]      │                  │
  │──run_sql(sql_v1)─────────────────────────▶│
  │◀──BQExecutionError───────────────────────│  (e.g. unknown column)
  │                         │                  │
  │──generate_sql(          │                  │   attempt 2 (sql_attempts=2)
  │   question,             │                  │
  │   sql_v1,               │                  │
  │   error_msg)───────────▶│                  │
  │◀──sql_v2────────────────│                  │
  │  [validate_sql: OK]      │                  │
  │──run_sql(sql_v2)─────────────────────────▶│
  │◀──rows[raw]──────────────────────────────│  success → continue normal path
  │                                                        OR
  │◀──BQExecutionError───────────────────────│  sql_attempts==2 → route to log_session(failed)
```

### Delete Confirmation Flow

```
User          CLI              Graph                     SQLite
 │             │                 │                           │
 │──/delete 3─▶│                 │                           │
 │             │──invoke()──────▶│                           │
 │             │                 │──get_report(3)────────────▶
 │             │                 │◀──report exists───────────│
 │             │                 │                           │
 │             │                 │  [confirm_delete: interrupt()]
 │             │◀──"Type YES..."─│                           │
 │◀──prompt───│                 │   (graph paused, state serialized)
 │             │                 │                           │
 │──"YES"─────▶│                 │                           │
 │             │──resume(YES)───▶│  confirmed=True            │
 │             │                 │──delete_report(3)─────────▶
 │             │                 │◀──deleted─────────────────│
 │             │                 │  [log_session]             │
 │             │◀──"Report 3 deleted."                       │
 │◀──display──│                 │                           │
 │             │                 │                           │
 │  (non-YES input)              │                           │
 │──"no"──────▶│                 │                           │
 │             │──resume("no")──▶│  confirmed=False           │
 │             │                 │  [log_session: cancelled]  │
 │             │◀──"Deletion cancelled."                     │
```

---

## 7. LangGraph State — Detailed Semantics

### Field-by-Field Semantics

| Field | Type | Set by | Read by | Notes |
|---|---|---|---|---|
| `messages` | `list` | All nodes | `synthesize_answer` | Append-only via `operator.add` reducer; standard LangGraph message accumulation |
| `session_id` | `str` | CLI at graph entry | `log_session` | UUID4; constant for all cycles in one CLI session |
| `start_time` | `float` | CLI at cycle entry | `log_session` | `time.monotonic()`; reset each question cycle |
| `question` | `str` | CLI | `rag_lookup`, `generate_sql`, `synthesize_answer` | Raw user question; never logged in full |
| `command` | `Optional[str]` | CLI | `handle_command` | Present when input starts with `/`; mutually exclusive with meaningful `question` |
| `rag_hit` | `bool` | `rag_lookup` | Graph edge router | Controls whether graph skips to `execute_query` or proceeds to `generate_sql` |
| `rag_result` | `Optional[dict]` | `rag_lookup` | `execute_query` (on hit), `generate_sql` (context) | Contains cached `sql` and `report_summary` |
| `sql_generated` | `Optional[str]` | `generate_sql`, `rag_lookup` (hit) | `validate_sql`, `execute_query` | The working SQL string; replaced on each retry |
| `sql_attempts` | `int` | Incremented by `generate_sql` | Edge routers after `execute_query`, `validate_sql` | Starts at 0; max 2; prevents infinite retry loop |
| `bq_result` | `Optional[list[dict]]` | `execute_query` | `mask_pii` | Raw rows; PII present; never sent to Gemini |
| `masked_result` | `Optional[list[dict]]` | `mask_pii` | `synthesize_answer`, `save_to_chromadb` | PII-stripped; safe for LLM |
| `tables_used` | `Optional[str]` | `execute_query` | `save_to_chromadb` | Comma-separated table names extracted from SQL; stored in ChromaDB metadata |
| `answer` | `Optional[str]` | `synthesize_answer` | CLI display | Final user-facing string |
| `pending_delete_id` | `Optional[int]` | `handle_command` | `confirm_delete`, `handle_command` (delete exec) | ID of report pending deletion |
| `confirmed` | `bool` | `confirm_delete` resume handler | Edge router after `confirm_delete` | Only `True` if user typed exact `"YES"` |
| `status` | `str` | Various nodes | `log_session` | Terminal field; determines log record status |

### interrupt() Mechanism

**Where it fires**: The `confirm_delete` node calls `langgraph.types.interrupt(value={"prompt": "Type YES to confirm deletion..."})`. This is a first-class LangGraph primitive introduced in LangGraph 0.2+.

**What happens at interrupt**:
1. The graph serializes the current `AgentState` to its checkpointer (in-memory for v1; SQLite-backed checkpointer recommended for production).
2. `.invoke()` returns to the CLI caller with the interrupt value as the response payload.
3. The CLI reads the interrupt prompt, displays it to the user, and collects their input.

**What resumes it**:
The CLI calls `graph.invoke(Command(resume=user_input), config={"configurable": {"thread_id": session_id}})`. LangGraph deserializes the state, injects `user_input` as the return value of `interrupt()`, and continues execution from `confirm_delete`.

**Routing after resume**:
```python
def route_after_confirm(state: AgentState) -> str:
    if state["confirmed"]:
        return "execute_delete"   # back into handle_command for the actual delete
    return "log_session"          # cancel path
```

`confirmed` is set by the `confirm_delete` node itself: it receives the resume value, checks `resume_value.strip() == "YES"`, and sets `state["confirmed"]` accordingly before returning.

**What happens on cancel**:
- `confirmed` remains `False`.
- `pending_delete_id` is cleared.
- Graph routes to `log_session` with `status="cancelled"`.
- User sees `"Deletion cancelled."`.
- No database write occurs.

**Why interrupt() over input()**:
See ADR-005. `input()` is a blocking call that destroys graph state; `interrupt()` preserves the full state snapshot and enables correct resumption. It also makes the confirmation testable without terminal mocking.

---

## 8. Security Design

### PII Masking

**What is masked**: The following column names are matched case-insensitively against every key in every row dict returned by BigQuery (exact list from requirements contract, defined once in `app/bq/masker.py` as `PII_COLUMNS`):

```
email, first_name, last_name, full_name, name, street_address,
city, state, country, zip, phone, gender, age, date_of_birth,
latitude, longitude
```

**Where masking runs**: In `app/bq/masker.py`, called from the `mask_pii` LangGraph node, which sits unconditionally between `execute_query` and `synthesize_answer`. There is no code path that sends `bq_result` to Gemini; only `masked_result` is passed forward.

**How matching works**: `{k.lower(): v for k, v in row.items()}` — both aliased column names (e.g. `u.email AS user_email`) and direct names are caught if the alias itself contains a PII token. For aliased columns not containing a PII token, masking will not trigger; this is by design — the analyst controlling the SQL controls projection.

**All-PII guard**: If `masker.py` determines that every column in the result is a PII column, it raises `AllPIIError`. The graph handles this by setting `answer = "Query returned only personal data, which cannot be displayed."` and routing directly to `log_session`.

**ChromaDB**: `upsert_golden_bucket` receives `masked_result` only, never `bq_result`. The question text in the document field does not contain SQL results.

**Logs**: `logger.py` stores `question_hash` (SHA-256 truncated to 16 chars), not the question itself. SQL is logged (it is structural, not PII), but not result rows.

### SQL Validation

**Comment stripping** (runs first, before any tokenization):
1. Single-line: regex `--[^\n]*` → replace with empty string.
2. Block: regex `/\*.*?\*/` with `re.DOTALL` → replace with empty string.
3. This prevents comment-bypass injections like `SELECT 1; DROP TABLE --`.

**Token check**:
1. After comment stripping, extract the first non-whitespace token.
2. Assert it equals `SELECT` (case-insensitive). Any other token → `SQLValidationError`.
3. Scan all tokens for forbidden keywords: `INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `TRUNCATE`, `MERGE`, `EXECUTE`, `EXEC`, `CALL`, `GRANT`, `REVOKE`. Any presence → `SQLValidationError` even inside a subquery.

**LIMIT enforcement**:
Regex check for `\bLIMIT\b` (case-insensitive). If absent, append `\nLIMIT 1000` to the SQL string before passing to BigQuery.

**Why validate before every execution**, even on RAG hits: The cached SQL in ChromaDB was validated when it was first inserted, but defensive re-validation is cheap and prevents any data integrity issues from corrupted ChromaDB records.

### interrupt()-Gated Deletion

The `delete_report` execution code path in `handle_command` is **only reachable** via the edge `confirm_delete → handle_command(confirmed=True)`. There is no direct edge from any other node to the delete execution branch. The LangGraph edge router enforces this:

```python
# This is the ONLY path that leads to actual database deletion
if state["confirmed"] and state["pending_delete_id"] is not None:
    crud.delete_report(session, state["pending_delete_id"])
```

A direct call to the CLI `/delete` command always routes through `handle_command → confirm_delete → interrupt()` before any `crud.delete_report` can be called.

---

## 9. Error Handling Table

| Failure Mode | Behaviour | Status |
|---|---|---|
| BQ syntax/runtime error (attempt 1) | Re-invoke `generate_sql` with original question + failed SQL + error message as context; `sql_attempts` incremented | — (retry) |
| BQ syntax/runtime error (attempt 2) | Route to `log_session`; `answer = "Could not generate a working query for this question. Please try rephrasing."` | `failed` |
| BQ empty result set | `answer = "No data found for this query. Try adjusting the time range or filters."` | `success` |
| Gemini 429 rate limit | Exponential backoff: sleep `1s × 2^n × (1 ± 0.20 jitter)`; retry up to cumulative 60s; then `answer = "LLM temporarily unavailable. Please try again in a moment."` | `failed` |
| Gemini non-429 error | Immediate fail; no backoff; `answer = "An error occurred with the AI service."` | `failed` |
| ChromaDB query miss | Proceed to `generate_sql` path; non-fatal | — |
| ChromaDB write failure (`upsert_golden_bucket`) | Log WARN; skip upsert; deliver answer normally; non-fatal | `success` |
| ChromaDB unavailable on query | Log WARN; return `{hit: False}`; proceed with SQL generation | — |
| SQLite error on any CRUD operation | Log ERROR; return neutral message to user; no stack trace displayed | `failed` |
| All-PII result set | `answer = "Query returned only personal data, which cannot be displayed."` | `out_of_scope` |
| SQL validation fail after 2 retries | `answer = "Unable to generate a safe query for this question."` | `failed` |
| Gemini returns empty SQL string | Treat as generation failure; increment `sql_attempts`; retry if attempts remain | — (retry) |
| Report ID not found on `/view` or `/delete` | `answer = "Report <id> not found."` (no interrupt fired for delete) | `failed` |
| `KeyboardInterrupt` in CLI | Catch in `cli.py` main loop; print `"Goodbye."` via rich; `sys.exit(0)` | — |

---

## 10. Edge Cases

**Edge Case 1: SQL valid syntax, wrong semantics**
Gemini generates syntactically correct SQL that answers a different question (e.g., returns orders from 2022 when asked about 2023). The validator passes it; BigQuery runs it; the answer is factually wrong. Mitigation: the Golden Bucket's cached SQL reduces exposure for common questions. For novel questions, this is a known LLM limitation. The LLM-as-judge quality gate (see QA section) is the primary detection mechanism. Post-MVP: add answer faithfulness check inline.

**Edge Case 2: Gemini returns empty SQL**
The LLM response parses to an empty string or whitespace. `validate_sql` raises `SQLValidationError` immediately. Graph routes to retry if `sql_attempts < 2`. On second empty response: fail path with `"Unable to generate a safe query."`. The retry prompt explicitly includes `"The previous attempt returned no SQL. Please generate a complete SELECT statement."`.

**Edge Case 3: User requests deletion of non-existent report ID**
`handle_command` calls `crud.get_report(session, id)` before setting `pending_delete_id`. If the report does not exist, it returns the error message `"Report <id> not found."` immediately and does **not** set `pending_delete_id` or route to `confirm_delete`. The interrupt is never fired, preventing a confusing confirmation prompt for a non-existent record.

**Edge Case 4: ChromaDB cold start (empty collection)**
First query to `query_golden_bucket` on a fresh install finds zero documents. ChromaDB returns an empty result list. The retriever handles this by checking `len(results["documents"][0]) == 0` and returning `{"hit": False, "similarity": 0.0}`. The graph proceeds normally to SQL generation. The seed script should be run before first use, but the system degrades gracefully without it.

**Edge Case 5: Result set where ALL columns are PII**
Example: `SELECT email, first_name, last_name FROM users LIMIT 10`. After masking, every value is `"[REDACTED]"`. `masker.py` detects this condition (all keys in every row match the PII list), raises `AllPIIError`, and the graph displays `"Query returned only personal data, which cannot be displayed."` This prevents a useless response of a table full of `[REDACTED]` values.

**Edge Case 6: Gemini returns SQL without LIMIT**
`validate_sql` checks for the absence of a `LIMIT` clause using a word-boundary regex (`\bLIMIT\b`, case-insensitive). If absent, it appends `\nLIMIT 1000` before execution. This prevents runaway full-table scans against BigQuery that would exhaust the 1TB free-tier quota. The appended LIMIT is logged in the JSONL record as the actual `sql_generated` so the user can see it in a saved report.

---

## 11. Open Questions / ADR Triggers

### D1: Embedding Model Choice

**Recommendation**: Use Gemini `text-embedding-004` (via `langchain-google-genai`).

**Reason**: The same API key already required for the LLM covers embeddings. No additional dependency. The model's semantic space is consistent with what Gemini-the-LLM "understands", which should improve RAG hit quality. Sentence-transformers requires a local model download (~90MB+), complicates the setup, and runs on CPU by default.

**Risk**: If Gemini API is unavailable, both LLM and embeddings fail simultaneously. Sentence-transformers would provide resilience. This is an acceptable trade-off for v1.

**ADR trigger**: ADR-004 (see `docs/decisions.md`).

### D2: ChromaDB Similarity Metric

**Recommendation**: Cosine similarity (ChromaDB default for embedding functions).

**Reason**: Cosine distance measures the angle between embedding vectors, not their magnitude. This is correct for semantic similarity of questions of varying lengths. L2 (Euclidean) distance is sensitive to vector magnitude and performs worse for text similarity tasks.

**Implementation note**: ChromaDB cosine distance is `1 - cosine_similarity`. Our 0.90 threshold translates to `distance <= 0.10` in ChromaDB query results.

**ADR trigger**: Document in ADR-002.

### D3: SQLAlchemy vs raw `sqlite3`

**Recommendation**: SQLAlchemy ORM (Core + ORM layer).

**Reason**: Type-safe model definitions, migration support via Alembic (future), clean session management with context managers, and testability through session injection. The overhead for two small tables is negligible. Raw `sqlite3` would require manual SQL strings scattered through `crud.py`.

**ADR trigger**: ADR-003 (see `docs/decisions.md`).

---

## 12. Design-Only Sections (Not Shipped in v1)

### Quality Assurance Strategy

**LLM-as-judge**: After `synthesize_answer` produces the answer, a secondary Gemini call (using a cheaper model — Haiku-tier equivalent) receives the question, the masked data rows, and the answer, and returns a JSON object: `{"faithful": bool, "confidence": float, "issues": [str]}`. If `faithful == False`, the answer is flagged with a warning prefix: `"⚠ Note: confidence in this answer is low."` The judge prompt is kept separate from the main synthesis prompt to avoid contamination.

**Golden set testing**: 20 hand-labeled Q→expected_answer pairs stored in `tests/golden_set.json`. The eval pipeline runs `run_sql` + `synthesize_answer` on each question and scores the output using ROUGE-L and an exact-match check on numeric figures. Target: >85% ROUGE-L on golden set before any release.

**Automated eval pipeline**: A CI step (triggered on each PR) runs `pytest tests/test_golden_set.py`. The test suite mocks Gemini responses using `pytest-recording` cassettes and uses the real MockBigQueryClient fixtures. A regression from baseline of >5 ROUGE-L points blocks the PR.

### Persona Management

A `config/persona.yaml` file controls the CLI's communication style. Fields:

```yaml
tone: formal          # formal | casual
verbosity: detailed   # brief | detailed
greeting_message: "Welcome to the Retail Analytics Agent."
max_answer_length: 500  # characters; truncation with "... (truncated)" suffix
```

`app/config.py` loads this via a `persona: PersonaConfig` field on `Settings`, using pydantic's `yaml` support or a custom validator. The `synthesize_answer` node injects the persona fields into the system prompt: `"Respond in a {tone} tone. Keep the answer under {max_answer_length} characters."` A CEO can edit `persona.yaml` and restart the CLI — no code change or redeploy required.
