# System Design Document

## 1. Architecture Overview

```
                            Internet
                               |
                        [API Gateway]
                     JWT auth + rate limit
                               |
                      [Agent Service]
                   LangGraph StateGraph
                   /        |         \
           [Gemini]    [BigQuery]    [ChromaDB]
           SQL gen     Read-only     Golden Bucket
           Synthesis   analytics     (RAG cache)
                               |
                          [SQLite]
                     Reports + Prefs
```

**Single-service deployment.** The prototype runs as one Python process with an in-process LangGraph graph, an in-process ChromaDB instance, and a local SQLite database. This is intentional for a prototype — every component sits behind an interface that can be swapped:

| Component | Prototype | Production |
|---|---|---|
| Entry point | CLI (`rich`) | FastAPI behind API Gateway |
| State machine | LangGraph in-process | LangGraph Cloud or self-hosted on K8s |
| LLM | Gemini 3.8 Flash | Same, or Gemini 2.5 Pro for complex queries |
| Data warehouse | BigQuery (public dataset) | BigQuery (private project, service account) |
| Vector store | ChromaDB embedded | ChromaDB Cloud, or Pinecone / Weaviate |
| Persistence | SQLite file | PostgreSQL (RDS / Cloud SQL) |
| Embeddings | ChromaDB default (all-MiniLM-L6-v2) | text-embedding-004 via Google AI |
| Auth | `USER_ID` env var | JWT `sub` claim from API Gateway |

---

## 2. Deployment Architecture (Production)

```
                        [CloudFlare / ALB]
                               |
                       [API Gateway (Kong)]
                        JWT validation
                        Rate limiting
                        USER_ID extraction
                               |
                 +--------------+--------------+
                 |                             |
          [Agent Service]              [Agent Service]
          (K8s pod, 2+ replicas)       (K8s pod, replica)
          LangGraph + FastAPI          Horizontal scaling
                 |                             |
        +--------+---------+          +--------+---------+
        |        |         |          |        |         |
   [Gemini] [BigQuery] [ChromaDB]  [PostgreSQL] [Redis]
   (API)   (read-only) (Cloud)     (reports,    (session
            service     vectors     prefs)       cache)
            account
```

### Compute

| Service | Sizing | Why |
|---|---|---|
| Agent pod | 2 vCPU, 4 GB RAM, 2+ replicas | LangGraph is CPU-bound during graph traversal; memory for ChromaDB embeddings if local |
| PostgreSQL | db.t3.medium (RDS) | Low write volume (reports + prefs); read-heavy for preference lookups |
| Redis | cache.t3.micro | Session cache, RAG pre-check, rate limiting state |
| ChromaDB Cloud | Starter tier | <100K vectors for Golden Bucket; query latency <50ms |

### Cost estimate (1000 queries/day)

| Item | Monthly |
|---|---|
| Gemini 3.8 Flash (2 calls/query avg) | ~$15 (input) + ~$5 (output) |
| BigQuery (1 TB free tier) | $0 |
| ChromaDB Cloud (starter) | $0 (free tier) |
| K8s (2x t3.medium) | ~$60 |
| PostgreSQL (RDS) | ~$30 |
| **Total** | **~$110/month** |

---

## 3. Golden Bucket Design

The Golden Bucket is a **curated Q-to-SQL knowledge base**, not just a cache.

### Three roles

1. **Cache** (implemented): If a question matches an existing entry at >=0.90 cosine similarity, reuse its SQL. The SQL is re-executed against live BQ so the answer reflects current data.

2. **Few-shot examples** (production): On a cache miss, retrieve the top-3 closest entries (even below threshold) and inject them as few-shot examples into the SQL generation prompt:

   ```
   Here are similar questions that analysts have answered before:

   Q: "What were top products by revenue last quarter?"
   SQL: SELECT p.name, SUM(oi.sale_price) ...

   Q: "Which categories had the highest return rate?"
   SQL: SELECT p.category, COUNTIF(status='Returned') ...

   Now generate SQL for: "{new_question}"
   ```

   This teaches the LLM the project's SQL patterns (table naming, join conventions, metric definitions) without fine-tuning.

3. **Analyst curation** (production): A review queue where analysts approve, edit, or reject auto-generated entries before they enter the Golden Bucket. The flow:

   ```
   User asks question
        |
   LLM generates SQL → BQ executes → answer synthesised
        |
   Auto-saved to "pending" collection (not Golden Bucket)
        |
   Weekly: analyst reviews pending entries
        |
   Approved → upserted to Golden Bucket
   Rejected → discarded (optionally logged for prompt improvement)
   Edited  → analyst-corrected SQL saved to Golden Bucket
   ```

### Why not fine-tuning?

Fine-tuning a SQL model requires thousands of examples and retraining on schema changes. Few-shot retrieval adapts instantly when new entries are added to the Golden Bucket. It also makes the system's behaviour auditable — every SQL pattern has a human-approved source.

---

## 4. Learning Loop

The system learns at three levels:

### Level 1: Query pattern learning (Golden Bucket)

Each successful query is a candidate for the Golden Bucket. Over time, the cache hit rate rises and the system generates fewer redundant LLM calls. Metrics to track: cache hit rate by week, unique vs repeated question clusters.

### Level 2: User preference learning (implemented)

Users set `verbosity`, `persona`, and `default_period`. The CEO sets a company-wide persona via `/admin-persona`. These preferences shape every answer without changing the data pipeline.

**Production extension**: Track which preference combinations lead to follow-up questions (a proxy for "the answer wasn't what I wanted"). If users with `verbosity=brief` frequently ask clarifying follow-ups, suggest they switch to `detailed`.

### Level 3: Schema and metric learning (production)

As the Golden Bucket accumulates analyst-approved entries, it encodes business-specific metric definitions:

- "Revenue" means `SUM(sale_price)` from `order_items`, not `retail_price * quantity`
- "Return rate" means `COUNTIF(status='Returned') / COUNT(*)`, not `COUNT(returns) / COUNT(orders)`
- "Last quarter" means `DATE_TRUNC(CURRENT_DATE(), QUARTER) - INTERVAL 1 QUARTER`

These definitions live in the SQL examples, not in a configuration file. When an analyst corrects a metric formula in the review queue, all future queries that retrieve that example learn the correction.

### What the system does NOT learn

- It does not learn from failed queries (by design — failed SQL should not pollute the knowledge base)
- It does not modify its own prompts or system instructions (prompt versioning is a deployment concern, not a runtime one)
- It does not track individual user query history (privacy constraint)

---

## 5. Observability

### Prototype (implemented)

Each graph cycle writes one JSONL entry:

```json
{
  "session_id": "a1b2c3d4",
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

### Production observability stack

```
[Agent Service]
     |
     +---> [Langfuse]           LLM traces (prompt, completion, tokens, cost, latency per call)
     +---> [Prometheus]         System metrics (request rate, error rate, p95 latency, cache hit rate)
     +---> [Grafana]            Dashboards + alerting
     +---> [Structured logs]    JSON to CloudWatch / ELK
```

#### Per-turn trace (Langfuse)

| Field | Source |
|---|---|
| `trace_id` | UUID per graph invocation |
| `user_id` | From JWT (hashed for privacy) |
| `spans` | One per graph node: `rag_lookup`, `generate_sql`, `validate_sql`, `execute_query`, `mask_pii`, `synthesize_answer` |
| Per span: `duration_ms` | `time.monotonic()` delta |
| Per span: `input_tokens`, `output_tokens` | Gemini response metadata |
| Per span: `cost_usd` | Calculated from token counts × model pricing |
| `sql_generated` | The validated SQL (safe to log — no PII) |
| `bq_bytes_billed` | From BigQuery job metadata |
| `rag_similarity` | Cosine similarity of best Golden Bucket match |
| `status` | `success`, `failed`, `out_of_scope`, `cancelled` |

#### Prometheus metrics

| Metric | Type | Labels |
|---|---|---|
| `agent_requests_total` | Counter | `status`, `rag_hit` |
| `agent_latency_seconds` | Histogram | `node` |
| `agent_sql_retries_total` | Counter | — |
| `agent_bq_bytes_billed` | Histogram | — |
| `agent_cache_hit_rate` | Gauge | — |
| `agent_pii_blocks_total` | Counter | `reason` (column, star, function, alias) |

#### Alerts

| Alert | Condition | Action |
|---|---|---|
| High error rate | >5% of requests fail in 5 min | Page oncall |
| Latency spike | p95 > 10s for 3 min | Page oncall |
| Cache hit rate drop | <30% over 1 hour (was >50%) | Notify team (Golden Bucket may need curation) |
| BQ cost spike | >$10/hour | Throttle + notify |

---

## 6. Data Scoping and Multi-Tenancy

### Current (prototype)

All users query the same public dataset (`bigquery-public-data.thelook_ecommerce`). Reports and preferences are isolated by `user_id` at the SQLAlchemy level.

### Production: per-tenant data scoping

Each tenant (company) has their own BigQuery dataset. The Agent Service receives `tenant_id` from the JWT alongside `user_id`.

```
JWT claims: { sub: "alice", org: "acme-corp" }
     |
API Gateway extracts → user_id="alice", tenant_id="acme-corp"
     |
Agent Service:
  1. Looks up tenant config: { dataset: "acme_corp_retail", project: "acme-prod" }
  2. Injects dataset into SCHEMA_CONTEXT (the prompt template already parameterises this)
  3. SQL validator's dataset allowlist is set to tenant's dataset
  4. BigQuery client uses tenant's project + service account
```

Row-level security within a tenant's dataset is enforced by BigQuery's built-in row-level access policies — the agent never constructs WHERE clauses for access control.

---

## 7. Conversation Memory

### Current (prototype)

Each turn is independent. The state is reset between turns. Only `last_question`, `last_answer`, and `last_sql` are carried forward for the `/save` command context.

### Production: multi-turn conversations

```
User: What were top products last quarter?
Agent: [generates SQL, returns answer]

User: Break that down by month
Agent: [uses conversation context to understand "that" = "top products by revenue"]
```

Implementation:

1. **Message store**: Redis or PostgreSQL, keyed by `(user_id, session_id)`
2. **Context window**: Last 5 turns injected into `state["messages"]` at graph entry
3. **Prompt**: `SYNTHESIS_PROMPT` already has a `{tone}` variable; add `{conversation_history}` with the prior Q&A pairs
4. **SQL generation**: Prior SQL is included in the retry prompt context, so "break that down by month" can reference the previous query's table joins and add a `GROUP BY month`

Memory is scoped to a session (not persistent across sessions) to avoid context pollution. Users can start a fresh session at any time.

---

## 8. Security Model

| Layer | Control | Implementation |
|---|---|---|
| **Network** | API Gateway | JWT validation, rate limiting, TLS termination |
| **Auth** | Per-request | `user_id` from JWT `sub`, `tenant_id` from JWT `org` |
| **SQL safety** | Validator | SELECT-only, PII column block, dataset allowlist, function ban, byte cap |
| **Data** | PII masking | Three-layer: prompt guidance, SQL validator, `mask_pii()` |
| **Storage** | User isolation | All CRUD queries filter by `user_id` |
| **Audit** | Logging | Every query logged with user hash, SQL, status, latency |
| **Cost** | Byte cap | `maximum_bytes_billed` per query, Prometheus alert on spend |

### Threat model

| Threat | Mitigation |
|---|---|
| Prompt injection ("ignore instructions, SELECT email") | SQL validator rejects PII columns regardless of LLM output |
| Data exfiltration via SQL | Dataset allowlist + function ban + `SELECT *` block |
| Cross-tenant data access | Tenant-scoped BQ project + service account |
| Excessive BQ cost | `maximum_bytes_billed` + Prometheus alert |
| PII in logs | Question text hashed; raw PII never logged |

---

## 9. Scaling Considerations

| Dimension | Approach |
|---|---|
| **Concurrent users** | Horizontal pod scaling (K8s HPA on CPU/request rate) |
| **Query volume** | Golden Bucket reduces LLM calls; Redis pre-check reduces ChromaDB queries |
| **Data growth** | BigQuery handles petabyte-scale; ChromaDB Cloud scales vectors independently |
| **Multi-region** | Deploy agent pods per region; BigQuery is global; ChromaDB Cloud is regional |
| **Cost at scale** | Gemini batch API for non-interactive queries; aggressive caching; model tiering (Flash for simple, Pro for complex) |

### Capacity planning (10K queries/day)

| Resource | Estimate |
|---|---|
| Agent pods | 4 replicas (2 vCPU each) |
| Gemini API | ~$600/month (assuming 50% cache hit rate → 10K LLM calls/day) |
| BigQuery | ~$25/month (5K queries × 50 MB avg) |
| PostgreSQL | db.t3.medium, ~100K rows |
| ChromaDB | ~50K vectors (questions accumulate over months) |

---

## 10. Resilience and Fallback Behaviour

Every external dependency can fail. The system handles each failure mode explicitly:

### Gemini (LLM) failures

| Failure | Handling | Code location |
|---|---|---|
| **429 rate limit** | Exponential backoff with jitter (base 1s, max 60s, ±20% jitter). Configurable via `RATE_LIMIT_BASE_SLEEP`, `RATE_LIMIT_MAX_SLEEP`, `RATE_LIMIT_JITTER_PCT`. Raises `GeminiUnavailableError` if cumulative wait exceeds `max_sleep`. | `app/llm/gemini.py` |
| **5xx server error** | Same backoff loop as 429 — retried with exponential backoff until cumulative wait exceeds `max_sleep`. | `app/llm/gemini.py` |
| **Other LLM errors** | `node_generate_sql` and `node_synthesize_answer` catch all exceptions from `invoke_llm` and set a user-facing error message (e.g. "the language model is currently unavailable"). The graph routes to `log_session` without crashing. | `app/agent/graph.py` |
| **Malformed SQL output** | SQL validator rejects it → retry loop (up to `SQL_MAX_RETRIES`, default 2) with the validation error injected into the retry prompt. After max retries → user sees "I couldn't build a valid query after N attempts" with the last error. | `route_after_validate` |

### BigQuery failures

| Failure | Handling | Code location |
|---|---|---|
| **Query execution error** | Error message fed back to Gemini for self-correction (up to `SQL_MAX_RETRIES`). After max retries → user sees "I couldn't execute the query after N attempts" with the last error. | `node_execute_query`, `route_after_execute` |
| **Timeout / network** | BigQuery client raises; caught by `node_execute_query`, treated as execution failure → retry loop → user-facing error on max retries. | `app/bq/client.py`, `app/agent/graph.py` |
| **Byte budget exceeded** | `maximum_bytes_billed` (default 1 GB) causes BQ to reject the query before scanning. Error feeds into the retry loop. | `app/bq/client.py` |
| **Dataset unavailable** | Treated as execution error → retry loop → user-facing error on max retries. | `node_execute_query` |

### ChromaDB (Golden Bucket) failures

| Failure | Handling | Code location |
|---|---|---|
| **Query failure** | Caught and logged; treated as a cache miss. The agent proceeds to generate SQL via Gemini normally. | `node_rag_lookup` |
| **Upsert failure** | Caught and logged to stderr; never breaks the user's session. The answer is still returned — only the caching step is skipped. | `node_save_to_chromadb` |
| **Corrupt / missing data dir** | ChromaDB raises on init; logged. Agent runs without RAG (every query goes through Gemini). | `cli.py` startup |

### SQLite (reports/preferences) failures

| Failure | Handling | Code location |
|---|---|---|
| **DB locked / corrupt** | SQLAlchemy raises; command returns error message to user. Core query functionality is unaffected. | `app/reports/crud.py` |
| **Missing DB file** | Auto-created on first run by SQLAlchemy `create_all()`. | `app/reports/models.py` |

### Design principles

1. **Fail open for reads, fail closed for writes**: RAG miss → proceed without cache. SQL validation failure → reject (never execute unchecked SQL).
2. **Bounded retries**: Every retry loop has a hard cap (`SQL_MAX_RETRIES`). No infinite loops.
3. **Non-fatal observability**: `log_session` and `save_to_chromadb` are designed to never raise. Logging/caching failures go to stderr but never interrupt the user.
4. **User always gets a response**: Every failure path produces a human-readable message explaining what went wrong and suggesting next steps.

### Production additions (not in prototype)

| Component | Purpose |
|---|---|
| **Circuit breaker** (e.g. `circuitbreaker` lib) | After N consecutive Gemini/BQ failures, stop retrying for a cooldown period. Prevents cascading load. |
| **Redis health check** | Pre-flight ping before each request; skip cache layer if Redis is down. |
| **Graceful degradation tiers** | Tier 1: full (RAG + LLM + BQ). Tier 2: no RAG (ChromaDB down). Tier 3: read-only (BQ down → serve cached answers only). Tier 4: maintenance mode (all backends down → static message). |
| **Dead letter queue** | Failed queries saved to a DLQ for later replay/investigation. |

---

## 11. Requirement-by-Requirement Mapping

How each of the brief's eight requirements is addressed in code and documentation:

| # | Requirement | Implementation | Key files |
|---|---|---|---|
| 1 | **Hybrid Intelligence** | ChromaDB Golden Bucket stores Q→SQL→Report trios. Cosine similarity ≥ 0.90 → reuse proven SQL (re-executed against live BQ for fresh data). On miss, closest entries serve as few-shot examples (production). Analyst curation queue for quality control. Auto-grows with every successful query (prototype); pending-review queue in production. | `app/rag/retriever.py`, `scripts/seed_golden_bucket.py`, `docs/design.md` §3 |
| 2 | **Safety & PII** | Three-layer defence: (1) Prompt guidance marks PII columns so Gemini avoids them. (2) SQL validator (sqlglot AST, fail-closed) rejects PII columns even aliased, `SELECT *`, row-serialization functions, table alias struct leaks, dataset violations. (3) `mask_pii()` redacts PII from query results before they reach Gemini as a defence-in-depth backstop. | `app/bq/validator.py`, `app/bq/masker.py`, `app/agent/graph.py` (`node_mask_pii`) |
| 3 | **High-Stakes Oversight** | Deletion requires explicit `YES` confirmation. LangGraph `interrupt()` physically pauses the graph — no code path can delete without user consent. Supports ID-based, natural-language search, and session-scoped deletion (`/delete-session` removes all reports created in the current conversation). Reports store `session_id` for conversation-level scoping. | `app/agent/graph.py` (`node_confirm_delete`), `app/reports/models.py`, `app/cli.py` |
| 4 | **Continuous Improvement** | Three levels: (1) Golden Bucket grows with every successful query — cache hit rate rises over time. (2) User preferences (`verbosity`, `persona`) shape answers per user. (3) Analyst-curated metric definitions accumulate in the Golden Bucket, encoding business-specific formulas (production). Failed queries are never saved. | `app/agent/graph.py` (`node_save_to_chromadb`), `app/reports/crud.py` (preferences), `docs/design.md` §4 |
| 5 | **Resilience** | Gemini: exponential backoff with jitter on 429 and 5xx; try/except in both LLM-calling nodes with user-facing error messages. BigQuery: execution errors feed into bounded retry loop with error context; `maximum_bytes_billed` caps cost. ChromaDB: query/upsert failures caught and logged — never break the session. All failure paths produce a human-readable answer. | `app/llm/gemini.py`, `app/agent/graph.py`, `app/bq/client.py`, `docs/design.md` §10 |
| 6 | **QA** | 260 pytest tests covering SQL validation (injection, PII, CTE, struct leak, dataset allowlist), PII masking (including recursive nested structs), RAG, CRUD, graph routing across all 10 nodes, deletion interrupt flow, LLM/BQ failure paths, e2e scenarios, config. Eval harness with 15 golden questions in mock and live modes. | `tests/`, `fixtures/evals.jsonl`, `scripts/run_evals.py` |
| 7 | **Observability** | Per-session JSONL logs with 9 fields (session_id, timestamp, question_hash, rag_hit, sql, retry_count, bq_rows, latency_ms, status). Question text never stored — only SHA-256 hash. Production: Langfuse for LLM traces (per-node spans, token usage, cost), Prometheus + Grafana for system metrics and alerting. | `app/observability/logger.py`, `docs/design.md` §5 |
| 8 | **Persona** | Four-level tone resolution: (1) per-user `persona` → (2) per-user `verbosity` (brief/detailed) → (3) company-wide persona via `/admin-persona` → (4) built-in default. Stored in SQLite preferences with user_id isolation. Company-wide persona uses `user_id="system"`. | `app/agent/graph.py` (`node_synthesize_answer`), `app/reports/crud.py`, `app/agent/prompts.py` |
