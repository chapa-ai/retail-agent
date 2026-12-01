# Workflow: Performance Audit

Systematic performance investigation and optimization for Python/LangGraph/BigQuery/ChromaDB/SQLite stack.

> Not yet wired as a `.claude/commands/*.md` slash command — run this manually by following the phases below. Agent names referenced here map to real Claude Code subagents/skills per `agents.md`'s Binding Strategy section (e.g. `implementer` → built-in `implementer` subagent, `code-reviewer` → built-in `reviewer` subagent).

## Trigger

- Response time regression detected
- DB CPU spike in monitoring
- ChromaDB query latency growing
- LLM token usage spike (Gemini rate limit)
- User-reported slowness

---

## Phase 1: Measure Baseline

Before any optimization:
1. Record current metrics (p50, p95, p99 response times)
2. Identify the slow path via profiling or tracing
3. Set a clear target (e.g., "reduce p95 from 800ms to 200ms")

Tools:
- BigQuery `INFORMATION_SCHEMA.JOBS_BY_PROJECT` for query cost/latency analysis
- ChromaDB `.count()` and query timing for vector store stats
- Structured logs — latency per LangGraph node, token counts per step
- `py-spy` or `cProfile` for Python CPU profiling

Output: `docs/perf-baseline.md` — current numbers, target numbers, identified bottleneck

Gate: Do not optimize without a measured baseline. Gut-feel optimization is prohibited.

---

## Phase 2: Root Cause

**Agent**: `debugger`
**Skill**: [`../skills/debugger.md`](../skills/debugger.md)

Categories to check:
- **DB**: N+1 queries, missing indexes, sequential scans, lock contention
- **Cache**: Cache miss rate too high, no caching for hot data, cache stampede
- **API**: Synchronous calls that could be parallel, missing pagination
- **Frontend**: Bundle size, render blocking, unnecessary re-renders, large images

Output: `docs/perf-analysis.md` — ranked list of bottlenecks with estimated impact

---

## Phase 3: Optimize (Highest Impact First)

**Agent**: `implementer`
**Skill**: [`../skills/implementer.md`](../skills/implementer.md)

One optimization at a time. Measure after each:
- If improvement matches estimate → continue
- If no improvement → revert and re-analyze

Common fixes for this stack:
- Cache BigQuery schema metadata (avoid repeated `INFORMATION_SCHEMA` calls)
- Trim conversation history passed to Gemini (reduce tokens)
- Smaller/cheaper Gemini model for router/classification nodes
- ChromaDB: reduce `n_results` if Golden Bucket queries are slow
- SQLite: add index on `saved_reports(user_id, session_id)`
- Batch ChromaDB upserts instead of one-by-one on session end

---

## Phase 4: Verify & Document

1. Re-measure all baseline metrics
2. Confirm target was met
3. Write `docs/perf-results.md` — before/after numbers
4. Add performance regression test if possible (e.g., assert query count < N)
