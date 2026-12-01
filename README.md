# Retail Data Analysis Agent

A production-designed AI chat assistant that lets retail executives ask natural-language questions about sales, orders, customers, and products — and receive accurate, PII-safe, cited answers backed by real BigQuery data.

Built as an AI Technical Assignment for OpsFleet.

---

## Table of Contents

1. [What it does](#what-it-does)
2. [Architecture](#architecture)
3. [Tech Stack & Why](#tech-stack--why)
4. [Agent Graph (Mermaid)](#agent-graph-mermaid)
5. [Production HLD vs Prototype](#production-hld-vs-prototype)
6. [Setup](#setup)
7. [Configuration](#configuration)
8. [Usage](#usage)
9. [Agent Capabilities](#agent-capabilities)
10. [Quality Assurance](#quality-assurance)
11. [Observability](#observability)
12. [Extending the System](#extending-the-system)
13. [Known Limitations](#known-limitations)

---

## What it does

Executives type plain English questions into a CLI. The agent:

1. Checks a **Golden Bucket** (ChromaDB) for a semantically similar past question — if found with ≥ 90% cosine similarity, reuses the proven SQL immediately
2. Otherwise generates SQL via **Gemini**, validates it, and executes it against **BigQuery** (`bigquery-public-data.thelook_ecommerce`)
3. Strips all PII from results before they reach the LLM
4. Synthesizes a plain-language answer, respecting the user's verbosity preference
5. Saves successful Q→SQL→Answer trios back to the Golden Bucket for future reuse
6. Lets users save, view, export, and delete their own named reports

---

## Architecture

The system is designed for production. The prototype implements the full agent core; surrounding infrastructure (API Gateway, Langfuse, Grafana, Redis) is specified in the HLD and ready to be wired in.

```
client (executive)
        │ HTTPS request
        ▼
┌─────────────────┐
│   API Gateway   │  JWT auth, rate limiting, routing        [production]
└────────┬────────┘
         │
         ▼
┌──────────────────────────────────────────────────────┐
│                   Agent Service                      │
│  LangGraph StateGraph · PII Masker · SQL Validator   │  [prototype + production]
└──┬──────────┬──────────────┬──────────────┬──────────┘
   │          │              │              │
   │ SQL      │ semantic     │ CRUD         │ cache
   │ query    │ search       │ reports      │ read/write
   ▼          ▼              ▼              ▼
BigQuery   ChromaDB        SQLite         Redis             [Redis: production only]
           (Golden          (Saved
            Bucket)         Reports +
                            Preferences)
   ▲
   │ prompt + context / LLM response
   ▼
Gemini LLM
(SQL generation, report synthesis)

   ▲                        ▲
   │ LLM traces             │ system metrics
   ▼                        ▼
Langfuse               Prometheus + Grafana                 [production only]
```

---

## Tech Stack & Why

| Component | Choice | Reason |
|---|---|---|
| **Agent framework** | LangGraph | Explicit state machine with conditional routing — far easier to audit, test, and extend than a free-form ReAct loop. Human-in-the-loop (deletion confirmation) is first-class via `interrupt()`. |
| **LLM** | Google Gemini (`gemini-3.8-flash`) | Low latency, low cost, strong SQL generation. Model is configurable via `GEMINI_MODEL` in `.env` — swap to any available Gemini model without code changes. |
| **Embeddings** | ChromaDB default (`all-MiniLM-L6-v2`) | Lightweight local embeddings; cosine similarity at 0.90 threshold gives reliable Golden Bucket cache hits. In production, swap to `text-embedding-004` via ChromaDB's `GoogleGenerativeAiEmbeddingFunction` for better semantic coverage. |
| **Vector store** | ChromaDB (embedded) | Zero-infrastructure local deployment for the prototype. Same API works with ChromaDB Cloud in production. Stores Q→SQL→Report trios as the "Golden Bucket". |
| **Data warehouse** | BigQuery | The dataset (`thelook_ecommerce`) lives there. Read-only connection — the SQL Validator enforces SELECT-only before any query reaches BQ. |
| **Persistence** | SQLite + SQLAlchemy | Lightweight, zero-config, sufficient for per-user saved reports and preferences. In production, swap to PostgreSQL by changing the engine URL — no other code changes needed. |
| **CLI** | Python `rich` | Readable, coloured terminal output for executives. Easily replaced by a FastAPI REST layer without touching the agent core. |
| **Observability** | Structured JSONL logs | Per-session log files with 9 fields (session_id, timestamp, question_hash, rag_hit, sql, retry_count, bq_rows, latency_ms, status). Question text is never stored — only its SHA-256 hash. In production: Langfuse for LLM traces, Prometheus + Grafana for system metrics. |

> **Design deep-dive**: See [`docs/design.md`](docs/design.md) for the full system design document covering deployment architecture, Golden Bucket curation, learning loop, observability stack, data scoping, conversation memory, security model, and scaling.

---

## Agent Graph (Mermaid)

This is the exact LangGraph StateGraph compiled at runtime (`app/agent/graph.py`):

```mermaid
flowchart TD
    START([START]) --> entry{Is slash command?}
    entry -- yes --> handle_command
    entry -- no --> rag_lookup

    rag_lookup --> rag_route{RAG result?}
    rag_route -- out_of_scope --> log_session
    rag_route -- hit --> execute_query
    rag_route -- miss --> generate_sql

    generate_sql --> validate_sql
    validate_sql --> validate_route{Valid?}
    validate_route -- "failed, retries left" --> generate_sql
    validate_route -- "failed, max retries" --> log_session
    validate_route -- ok --> execute_query

    execute_query --> exec_route{BQ result?}
    exec_route -- "failed, retries left" --> generate_sql
    exec_route -- "failed, max retries" --> log_session
    exec_route -- ok --> mask_pii

    mask_pii --> synthesize_answer
    synthesize_answer --> save_to_chromadb
    save_to_chromadb --> log_session

    handle_command --> cmd_route{Pending delete?}
    cmd_route -- yes --> confirm_delete
    cmd_route -- no --> log_session

    confirm_delete -- confirmed --> handle_command
    confirm_delete -- cancelled --> log_session

    log_session --> END([END])
```

**Key design decisions visible in the graph:**

- **RAG-first**: every question hits the Golden Bucket before touching BigQuery or the LLM — eliminates redundant BQ costs for repeat queries
- **Bounded self-correction**: SQL generation retries up to `SQL_MAX_RETRIES` (default 2) with the BQ error injected into the retry prompt; never loops forever
- **Human gate on destructive ops**: `/delete` always routes through `confirm_delete` which calls `interrupt()` — the graph is physically paused until the user types `YES`
- **Non-fatal observability**: `log_session` and `save_to_chromadb` never raise — failures go to stderr but never break the user's session

---

## Production HLD vs Prototype

The HLD describes the full production system. The prototype implements the agent core completely; the surrounding infrastructure is specified and ready to integrate:

| Layer | Production HLD | Prototype |
|---|---|---|
| Client interface | HTTPS via API Gateway | CLI (`rich`) |
| Authentication | JWT tokens in API Gateway | `USER_ID` env variable |
| Agent core | LangGraph + PII Masker + SQL Validator | ✅ Fully implemented |
| LLM | Gemini | ✅ Fully implemented |
| BigQuery | Read-only SQL execution | ✅ Fully implemented |
| Golden Bucket | ChromaDB semantic cache | ✅ Fully implemented |
| Saved Reports | SQLite CRUD | ✅ Fully implemented |
| User Preferences | SQLite, applied to LLM prompts | ✅ Fully implemented |
| Cache layer | Redis (response caching) | Not in prototype |
| LLM observability | Langfuse (traces, token usage, latency per node) | JSONL logs per session |
| System observability | Prometheus + Grafana | Not in prototype |
| Horizontal scaling | Stateless Agent Service behind load balancer | Single process |

**What makes the prototype production-extensible:**

- `BigQueryClient` is an abstract base class — swap `MockBigQueryClient` ↔ `RealBigQueryClient` ↔ any future client without touching agent code
- The LangGraph graph is built by `build_graph()` with injected dependencies — swapping any component (BQ client, ChromaDB, Gemini, DB session) requires only changing the call site in `cli.py`
- New capabilities (email reports, chart generation, Slack integration) = new tool function in `tools.py` + new command in `node_handle_command` — zero changes to the graph structure or state schema

---

## Setup

### Prerequisites

- Python 3.11–3.13 (3.14+ not yet supported by `onnxruntime`, a `chromadb` dependency)
- Google Cloud project with BigQuery API enabled
- Gemini API key ([Google AI Studio](https://aistudio.google.com))
- GCP Application Default Credentials configured

### Install

```bash
git clone <repo-url>
cd retail-agent
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Configure

```bash
cp .env.example .env
# Edit .env — set GEMINI_API_KEY and GCP_PROJECT_ID at minimum
```

### Authenticate with GCP

```bash
gcloud auth application-default login \
  --scopes=https://www.googleapis.com/auth/cloud-platform
```

> **Important:** `GCP_PROJECT_ID` must be your own GCP project (not `bigquery-public-data`) — BigQuery jobs run against your project for billing. The dataset itself (`bigquery-public-data.thelook_ecommerce`) is public and free to query within the 1 TB/month free tier.

### Run

```bash
python3 -m app.cli
```

### Run tests

```bash
pytest tests/ -q
# 260 tests, all passing
```

---

## Configuration

All configuration via environment variables or `.env`:

| Variable | Default | Description |
|---|---|---|
| `GEMINI_API_KEY` | **required** | Gemini API key from Google AI Studio |
| `GCP_PROJECT_ID` | `bigquery-public-data` | Your GCP project for BQ job billing |
| `USER_ID` | `default` | Current user identity — reports are private per user |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Any available Gemini model ID |
| `BQ_MAXIMUM_BYTES_BILLED` | `1000000000` | Hard byte cap per BQ query (1 GB) |
| `EMBEDDING_MODEL` | `models/text-embedding-004` | Reserved for production: Google embedding model (not yet wired; prototype uses ChromaDB default) |
| `RAG_SIMILARITY_THRESHOLD` | `0.90` | Cosine similarity threshold for cache hits |
| `SQL_MAX_RETRIES` | `2` | Max SQL generation+execution retry attempts |
| `SQL_DEFAULT_LIMIT` | `1000` | LIMIT appended to all generated SQL queries |
| `CHROMA_PERSIST_DIR` | `data/chroma` | ChromaDB persistence directory |
| `SQLITE_DB_PATH` | `data/retail_agent.db` | SQLite database path |
| `LOG_DIR` | `logs` | Directory for JSONL session logs |

> **Note on Gemini model availability:** The default model is `gemini-3.8-flash`. If you get a model error, set `GEMINI_MODEL` to any model available to your API key in `.env`.

---

## Usage

```
Retail Data Analysis Agent
Ask me anything about sales, orders, customers, or products.
Type /help for commands, /quit to exit.

You: What were total sales by category last quarter?
You: Which products have the highest return rate?
You: Why did our revenue spike in March?
You: Create a report for Q1 including insights and action items for Q2
```

### Slash Commands

| Command | Description |
|---|---|
| `/save <name>` | Save the last answer as a named report |
| `/list` | List all your saved reports |
| `/view <id>` | View a saved report by ID |
| `/export <id>` | Export a report as a Markdown file to `exports/` |
| `/delete <id>` | Delete a report by ID (requires `YES` confirmation) |
| `/delete <text>` | Natural-language delete — searches name/question/answer, shows matches, then asks `YES` |
| `/delete-session` | Delete all reports saved in this conversation (requires `YES` confirmation) |
| `/admin-persona <text>` | Set company-wide default tone (applies to all users without a personal persona) |
| `/set <key> <value>` | Set a user preference |
| `/prefs` | Show all current preferences |
| `/help` | Show help |
| `/quit` | Exit |

### User Preferences

| Key | Value | Effect |
|---|---|---|
| `verbosity` | `brief` | Answers in 2–3 sentences or a short bullet list |
| `verbosity` | `detailed` | Full analysis with trends, comparisons, and key takeaways |
| `persona` | any text | Custom tone instruction that overrides `verbosity` (e.g. `Be formal and use bullet points.`) |

Tone resolution priority (highest first):
1. Per-user `persona` (set with `/set persona ...`)
2. Per-user `verbosity` (set with `/set verbosity brief|detailed`)
3. Company-wide persona (set with `/admin-persona ...`)
4. Built-in default tone

> **Prototype note:** `/admin-persona` has no permission check — any user can run it. In production, gate it behind an `admin` role check in the API Gateway (see Known Limitations).

```
# Company-wide tone (all users unless they override)
You: /admin-persona You are a retail analyst. Lead with KPIs, then explain trends.

# Individual override
You: /set persona You are a CFO advisor. Always cite numbers and use formal language.

You: /set verbosity detailed
You: What are the top 5 products by revenue?
```

---

## Agent Capabilities

The system demonstrates all five capabilities from the assignment:

### 1. Natural Language → SQL → Answer

```
You: What are the top 5 products by revenue?
→ Generates SELECT, validates, executes against BigQuery, synthesizes answer
```

### 2. Golden Bucket (Hybrid Intelligence)

```
You: Top 5 products by revenue?   ← second time asking
→ RAG hit (similarity=0.97) — reuses proven SQL, skips LLM generation entirely
```

The Golden Bucket is seeded with analyst-verified Q→SQL→Report trios via `scripts/seed_golden_bucket.py` and grows automatically with every successful query. This implements the assignment's requirement that the agent "understand how analysts previously interpreted questions and apply similar logic to new queries."

**Golden Bucket design:**
- Each entry stores: question (embedded), SQL, answer summary, tables used, timestamp
- Embeddings are computed with ChromaDB's default model (`all-MiniLM-L6-v2`); in production, swap to `text-embedding-004` via ChromaDB's `GoogleGenerativeAiEmbeddingFunction`
- Similarity threshold 0.90 is intentionally high — a miss is preferable to returning SQL for a different question
- On a hit the original SQL is re-executed against live BQ, so the answer reflects current data not the cached summary
- Curation: `scripts/seed_golden_bucket.py` lets analysts add hand-verified pairs; the auto-grow path (`node_save_to_chromadb`) only saves `status=success` entries so failed queries don't pollute the cache
- **Prototype note:** auto-growth (saving every successful query) is intentional for the prototype to demonstrate the learning loop. In production, auto-saved entries would go to a "pending" review queue — only analyst-approved entries enter the Golden Bucket (see `docs/design.md` §3)

### 3. PII Safety

```
You: Show me user emails and names
→ "The query result contains only personal information that cannot be shared."
```

PII columns (`email`, `first_name`, `last_name`, `latitude`, `longitude`, etc.) are redacted at the code layer before data reaches Gemini. If all columns in a result are PII, the query is blocked entirely with a safe error message.

### 4. High-Stakes Oversight (Deletion with Confirmation)

```
You: /delete 3
Delete report (ID: 3)? Type YES to confirm, or anything else to cancel:
Confirm: YES
→ Report 3 deleted.
```

The LangGraph graph physically pauses via `interrupt()` — no code path can delete a report without the user's explicit `YES`. Anything else (empty input, `no`, Ctrl+C) cancels the operation.

### 5. Saved Reports with User Privacy

```
# As user alice:
USER_ID=alice python3 -m app.cli
You: /save quarterly-analysis
→ Report saved with ID 4.

# As user bob — in a separate terminal:
USER_ID=bob python3 -m app.cli
You: /list
→ No saved reports yet.   ← cannot see alice's reports
```

Each user sees only their own reports. All CRUD operations filter by `user_id` at the database level. In production, `USER_ID` is extracted from the JWT `sub` claim by the API Gateway.

---

## Quality Assurance

### Test Coverage

```bash
pytest tests/ -q
# 260 tests, all passing
```

| Area | What is tested |
|---|---|
| `tests/bq/` | SQL validator (injection, DDL blocking, LIMIT enforcement), PII masker (redaction, AllPIIError), BQ client error wrapping |
| `tests/rag/` | Golden Bucket query (hit/miss/threshold), upsert, similarity calculation, ChromaDB failure handling |
| `tests/reports/` | CRUD with user_id isolation, preference get/set/upsert |
| `tests/agent/` | Graph routing across all 10 nodes, deletion interrupt flow, tool factory correctness |
| `tests/llm/` | Gemini client rate limiting, retry with backoff, error handling |
| `tests/observability/` | JSONL log format, question hashing (never stores raw text), non-fatal error handling |
| `tests/test_e2e.py` | Full end-to-end scenarios A–G using MockBigQueryClient |
| `tests/test_config.py` | Settings defaults, required fields, .env.example field coverage |
| `tests/test_cli.py` | CLI helpers, `_run_once` routing, interrupt detection |

### Eval Harness

A golden-question eval suite (`fixtures/evals.jsonl`) covers 15 representative questions. Two modes:

| Mode | What it tests | What it doesn't test |
|---|---|---|
| `--mock` (default) | SQL validation, PII masking, dataset allowlist, pipeline integration | SQL generation quality (uses pre-approved SQL) |
| `--live` | End-to-end: Gemini generates SQL → validation → mock BQ → masking → Gemini synthesises answer | Numerical correctness (runs against fixture data, not real BQ) |

```bash
python scripts/run_evals.py           # mock: validates pipeline with pre-approved SQL
python scripts/run_evals.py --live    # live: real Gemini generates SQL (requires GEMINI_API_KEY)
```

The mock mode verifies that analyst-approved SQL passes all safety checks (new PII alias detection, `SELECT *` blocking, dataset allowlist) and that fixture data flows through the masker without errors. It does **not** test SQL generation quality — that requires `--live` mode with a real API key.

### SQL Safety

The SQL Validator (`app/bq/validator.py`) enforces before any query reaches BigQuery:

- **SELECT-only**: blocks INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, TRUNCATE
- **Comment stripping**: prevents `-- bypass` injection patterns
- **LIMIT enforcement**: appends `LIMIT 1000` to prevent unbounded scans
- **Semicolon blocking**: prevents statement chaining (`SELECT 1; DROP TABLE`)
- **PII alias detection**: sqlglot AST parsing blocks `SELECT email AS x` — column renames can't bypass the mask
- **`SELECT *` blocking**: forces explicit column listing to prevent accidental PII leaks
- **Function ban**: blocks `TO_JSON_STRING`, `TO_JSON`, `FORMAT` — row-serialization functions that embed PII in computed columns
- **Table alias block**: rejects `SELECT u FROM users u` and `ARRAY_AGG(u)` — prevents full-row struct leaks
- **Dataset allowlist**: sqlglot Table node extraction — only `thelook_ecommerce` tables allowed (comma-joins and backtick variations caught)
- **Byte cap**: `maximum_bytes_billed` set on every real BQ job (default 1 GB, configurable)
- **Fail-closed**: sqlglot parse failure = rejection (never degrades to unchecked execution)

### PII Protection (Three Layers)

1. **LLM prompt**: schema context marks PII columns explicitly so Gemini avoids selecting them in the first place
2. **SQL validator** (sqlglot AST — fail-closed, parse failure = rejection):
   - Rejects any query that selects a PII column, even if aliased (`SELECT email AS x` → rejected)
   - Blocks `SELECT *` to force explicit column listing
   - Bans row-serialization functions (`TO_JSON_STRING`, `TO_JSON`, `FORMAT`) that embed PII in computed columns
   - Blocks selecting a table alias/name as a value (`SELECT u FROM users u`, `ARRAY_AGG(users)`) — returns entire row struct
3. **Code enforcement**: `mask_pii()` recursively redacts all PII columns from every row — including nested dicts and lists (e.g. from struct columns or `ARRAY_AGG`) — before they reach Gemini as a defence-in-depth backstop

**Known limitation**: The function ban is a blocklist, not an allowlist. Novel serialization approaches (e.g. a UDF) could bypass it. The masker is the last line of defence for any rows that reach execution.

---

## Observability

### Prototype (current)

Every agent cycle writes one JSONL entry to `logs/session_<uuid>.jsonl`:

```json
{
  "session_id": "a1b2c3d4...",
  "timestamp_utc": "2026-12-01T08:10:00+00:00",
  "question_hash": "3f7a9c2b1d4e5f6a",
  "rag_hit": false,
  "sql_generated": "SELECT p.category, SUM(oi.sale_price) ...",
  "retry_count": 0,
  "bq_rows_returned": 12,
  "latency_ms": 1842,
  "status": "success"
}
```

Question text is **never logged** — only its SHA-256 hash. This enables question frequency analysis without storing sensitive business queries.

### Production

| Tool | Purpose |
|---|---|
| **Langfuse** | LLM traces, token usage, latency per graph node, prompt versioning |
| **Prometheus** | System metrics: request rate, error rate, BQ query latency, cache hit rate |
| **Grafana** | Oncall dashboard: p95 latency, RAG hit ratio, SQL retry rate, error trends |

The transition from JSONL logs to Langfuse requires adding a Langfuse callback to the Gemini client — no agent graph changes needed.

---

## Extending the System

The architecture is designed so new capabilities require minimal changes:

### Add a new slash command

```python
# 1. Add tool factory in app/agent/tools.py
def make_email_report_tool(db_session, smtp_config):
    def email_report(report_id: int, recipient: str) -> str:
        report = crud_get_report(db_session, report_id)
        # ... send email
        return f"Report emailed to {recipient}."
    return email_report

# 2. Handle it in app/agent/graph.py → node_handle_command
if cmd.lower().startswith("/email "):
    ...
```

### Add a new data source

```python
# Implement the abstract interface in app/bq/client.py
class MySQLClient(BigQueryClient):
    def run_query(self, sql: str) -> list[dict]:
        ...

# Inject at startup in app/cli.py — zero other changes
bq_client = MySQLClient(connection_string=...)
```

### Replace CLI with REST API

The agent core (`build_graph`, `graph.invoke`) has no CLI dependency. Replace `cli.py` with a FastAPI endpoint:

```python
@app.post("/query")
async def query(request: QueryRequest, user: User = Depends(jwt_auth)):
    result = graph.invoke(initial_state, config={"configurable": {"thread_id": user.id}})
    return {"answer": result["answer"]}
```

Zero changes to agent logic, graph, tools, or state.

---

## Known Limitations

| Limitation | Detail | Production solution |
|---|---|---|
| **Single-turn only** | Each question is a fresh graph invocation — no conversation memory across turns | Add a messages store (Redis or PostgreSQL) keyed by `session_id`; populate `state["messages"]` with prior turns |
| **CLI only** | No REST API, no web UI | Wrap `build_graph` in FastAPI; `USER_ID` comes from JWT `sub` claim |
| **USER_ID via env** | User identity set in `.env`, not authenticated | API Gateway validates JWT, extracts `sub` as `user_id` before forwarding to Agent Service |
| **No Redis cache** | Every query hits ChromaDB | Add Redis layer in front of ChromaDB for sub-millisecond repeat lookups |
| **Gemini model availability** | Default `gemini-3.8-flash` requires a valid API key | Set `GEMINI_MODEL` to any model available to your key in `.env` |
| **SQLite only** | Not suitable for concurrent multi-user load | Change `get_engine()` in `models.py` to a PostgreSQL URL — SQLAlchemy handles the rest |
