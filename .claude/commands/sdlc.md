---
description: Full SDLC pipeline — requirements through final review — for building a new feature or the initial prototype end-to-end
---

Run the SDLC pipeline described in `ai/workflows/sdlc.md`, using the role→binding mapping in `ai/agents.md` (Binding Strategy section) and the gate rules in `ai/config/human-gates.md`. The feature request is: `$ARGUMENTS`

You are acting as the orchestrator. Read `CLAUDE.md` and any existing `docs/*.md` before starting. Announce which phases will run and the first gate the user will hit, then proceed.

For every phase below marked **Custom**: call `Agent(subagent_type: "general-purpose")` and paste the contents of the referenced `ai/skills/*.md` file as the task's system-prompt/context, plus the phase's actual input files. For phases marked **Built-in**: call the named subagent or skill directly — do not re-implement its prompt.

## Phase 1 — Requirements (Custom: `analyst`)

Skill: `ai/skills/analyst.md`. Input: the feature request. Output: `docs/requirements.md`.

🔴 **HARD GATE** — use `AskUserQuestion`: show a short summary of the requirements, ask to approve or request changes. Do not proceed without an explicit approve.

## Phase 2 — Tech Design (Built-in: `designer`)

`Agent(subagent_type: "designer")`. Feed it `docs/requirements.md` as the primary input. Also pass `ai/skills/architect.md` as extra context for stack-specific conventions (Python/LangGraph/BigQuery/ChromaDB patterns). Output: `docs/tech-design.md`.

🟡 **SOFT GATE** — use `AskUserQuestion`: surface the 2-3 key decisions (data model, ChromaDB vs alternatives, SQL generation strategy) with your recommendation. User can redirect before the design reviewer spends effort on something structurally wrong; a non-response / any answer lets you proceed.

## Phase 3 — Design Review (Built-in: `design-reviewer`)

`Agent(subagent_type: "design-reviewer")`. Output: `docs/design-review.md` with a READY/BLOCKED verdict.

🔴 **HARD GATE** — if BLOCKED, `AskUserQuestion`: fix the design (loop back to Phase 2) vs. accept risk and proceed (requires a reason, log it to `docs/decisions.md`). If READY, proceed without asking.

## Phase 4 — Implementation Planning (Built-in: `planner`)

`Agent(subagent_type: "planner")`. Output: `docs/implementation-plan.md`. No gate — mechanical phase.

## Phase 5 — Plan Review (Custom: `plan-reviewer`)

Skill: `ai/skills/plan-reviewer.md`. Input: `docs/implementation-plan.md`, `docs/tech-design.md`, `docs/requirements.md`. Output: `docs/plan-review.md` with BLOCKER/MAJOR/MINOR findings.

🔴 **HARD GATE** — `AskUserQuestion`: show iteration count, estimates, and any BLOCKER/MAJOR risks flagged. Approve or revise a specific iteration.

## Phase 6 — Implementation (Built-in: `implementer`, fanned out)

Group the plan's iterations into batches: independent iterations run in parallel (single message, multiple `Agent(subagent_type: "implementer")` calls); dependent ones run sequentially. If two parallel iterations touch overlapping files, launch them with `isolation: "worktree"` to avoid write conflicts, then merge.

Each implementer call gets a Worker Brief per `ai/config/orchestrator-pattern.md`: task, relevant files, constraints, output format, explicit scope boundary. Pass `ai/skills/implementer.md` as extra context for stack-specific patterns.

🟡 **SOFT GATE on scope creep only** — if an implementer flags something outside its assigned scope, `AskUserQuestion`: add to current iteration / file follow-up / stop and redesign. Otherwise no gate between iterations.

## Phase 7 — Final Review (parallel: `reviewer` + `/security-review` + Custom `tester`)

In one message, launch:
- `Agent(subagent_type: "reviewer")` — code quality on the full diff
- `Skill(skill: "security-review")` — OWASP-style audit, focus on SQL injection, PII leakage, prompt injection
- `Agent(subagent_type: "general-purpose")` with `ai/skills/tester.md` as context — verify AC coverage from `docs/requirements.md`, report COVERED/MISSING, do not write missing tests yet

Aggregate all three. Also do a final requirements-traceability pass: does every MUST acceptance criterion from `docs/requirements.md` trace to shipped code + a passing test?

🔴 **HARD GATE for HIGH/CRITICAL findings or missing MUST-AC coverage** — `AskUserQuestion` per finding batch: approve proposed fix / different approach / accept risk (override, logged). Route approved fixes back to a scoped `implementer` call, then re-run only the affected worker.

MEDIUM/LOW findings: fix autonomously, log to `docs/decisions.md`, no gate.

## Phase 8 — Done

Write a short summary directly (no formatter subagent needed): what shipped, gates hit, decisions made, `docs/decisions.md` entries added. Also generate a README.md at the project root with setup instructions and an example run.
