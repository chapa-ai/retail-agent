# Retail Data Analysis Agent

AI-powered chat assistant for retail executives to query and analyze e-commerce data via natural language. Built with Python/LangGraph/BigQuery/Gemini.

## Quick Start

Real, invokable slash commands (`.claude/commands/`):

| Goal | Command |
|---|---|
| Ship a new feature end-to-end | `/sdlc <feature request>` |
| Review the current diff | `/pr-review [base branch]` |
| Emergency P1 fix | `/hotfix <issue>` |

Everything else in `ai/workflows/` is a documented process, not yet a slash command — read the file and follow the phases manually (each names which real Claude Code subagent/skill to use, per `ai/agents.md`'s Binding Strategy):

| Goal | Workflow doc |
|---|---|
| Verify before release | `ai/workflows/full-verify.md` |
| Hunt a hard bug | `ai/workflows/bug-hunt.md` |
| Refactor safely | `ai/workflows/refactor.md` |
| Performance audit | `ai/workflows/perf-audit.md` |
| SQLite schema change | `ai/workflows/db-migration.md` |

---

## Directory Layout

```
CLAUDE.md               # This file — entry point
.claude/commands/       # Real slash commands (/sdlc, /pr-review, /hotfix)
ai/
  agents.md             # Agent registry — roles, inputs, outputs, binding
  config/
    models.md           # Model tiering (Opus/Sonnet/Haiku)
    human-gates.md      # Where humans approve — 🔴 HARD, 🟡 SOFT, 🟢 INFO
    orchestrator-pattern.md
  workflows/
    sdlc.md             # Full SDLC pipeline (requirements → done)
    full-verify.md      # Pre-release verification suite
    bug-hunt.md         # Deep bug investigation
    hotfix.md           # Fast-path fix with minimal blast radius
    refactor.md         # Safe refactor with regression guard
    perf-audit.md       # Performance profiling and optimization
    db-migration.md     # SQLite schema change guide
  skills/
    analyst.md          # Feature request → testable requirements, ACs, NFRs
    architect.md        # Requirements → tech design (LangGraph/BigQuery/ChromaDB)
    planner.md          # Tech design → shippable iterations
    plan-reviewer.md    # Implementation plan audit — BLOCKER/MAJOR/MINOR
    implementer.md      # Coding patterns (Python/LangGraph/BigQuery/CLI)
    reviewer.md         # Code & design review — severity levels
    security-reviewer.md
    tester.md           # pytest tests, agent evals coverage
    final-reviewer.md   # Pre-ship gate
    debugger.md         # Root cause analysis
app/                    # Application code
  agent/                # LangGraph workflow + ReAct agent + tools
  rag/                  # ChromaDB Golden Bucket retriever
  bq/                   # BigQuery client + PII masking + SQL validation
  reports/              # Saved Reports CRUD (SQLite)
  observability/        # Structured logging + metrics
  config.py             # pydantic-settings Settings
  cli.py                # CLI entry point (rich)
docs/                   # Artifacts: requirements.md, tech-design.md, decisions.md
data/                   # Local SQLite DB + ChromaDB persistent store (gitignored)
```

---

## Configuration

| File | Purpose |
|---|---|
| `.env` | Secrets — `GEMINI_API_KEY`, `GCP_PROJECT_ID` |
| `.env.example` | Template — commit this, never `.env` |
| [`ai/config/models.md`](ai/config/models.md) | Model tiering (Opus/Sonnet/Haiku) |
| [`ai/config/human-gates.md`](ai/config/human-gates.md) | Where humans approve — 🔴 HARD, 🟡 SOFT |
| [`ai/config/orchestrator-pattern.md`](ai/config/orchestrator-pattern.md) | Orchestrator + Workers pattern |

---

## Tech Stack

- **Interface**: CLI — Python `rich`, `asyncio.run()` entry point
- **Agent framework**: LangGraph (workflow/state), LangChain (ReAct, tools)
- **LLM**: Google Gemini (`gemini-2.0-flash` default, via `langchain-google-genai`)
- **Data**: Google BigQuery (read-only, `bigquery-public-data.thelook_ecommerce`)
- **Knowledge store**: ChromaDB (embedded, persistent) — Golden Bucket RAG (Q→SQL→Report trios)
- **Persistence**: SQLite — Saved Reports, user preferences
- **Observability**: Python `logging` (structured), per-session trace logs

---

## Core Principles

1. **Orchestrator + Workers** — Opus orchestrates, Sonnet executes, Haiku formats (~40% cheaper than all-Opus)
2. **Human gates on high-stakes decisions** — AI proposes, human approves (🔴 HARD gates block the pipeline)
3. **Small agents, single responsibility** — each worker does one thing well
4. **Docs as contracts** — agents communicate through files in `docs/`, not chat
5. **Calculations in code, not in prompt** — aggregations done in SQL/Python, never asked of the LLM
6. **SELECT-only BigQuery** — LLM-generated SQL validated before execution, read-only connection
7. **PII stripped before LLM sees data** — email, name, address removed in BigQuery tool layer
8. **Self-correction is bounded** — max 2 SQL retries, then fail gracefully
9. **Context survives in `docs/`, not chat** — durable state belongs in `docs/*.md`
10. **`.claudeignore` is a hard boundary** — agents never read `data/`, `.env*`, `venv/`

---

## Dataset

`bigquery-public-data.thelook_ecommerce` — tables: `orders`, `order_items`, `products`, `users`

BigQuery free tier: 1TB compute/month — sufficient for development and testing.
