# Plan Review: Retail Data Analysis Agent

**Reviewed by**: plan-reviewer agent
**Date**: 2026-11-26

---

## Verdict: NEEDS_REVISION

One BLOCKER finding. See below.

---

## BLOCKER Issues

### BLOCKER-1: US-001 AC-005 (out-of-scope question detection) has no implementation path, no graph node, and no test — but the traceability matrix claims full coverage

**Iteration(s) affected**: All — the gap spans every iteration.

**Problem**: US-001 AC-005 (MUST) requires that when an Executive types a question that cannot be answered from the available tables (e.g., "What is the weather today?"), the system displays a clear out-of-scope message without executing any query. This acceptance criterion is listed as "MUST" in requirements and is included in the traceability matrix under US-001 as "AC-001 through AC-006 — covered by Iterations 9, 11, 13, 15."

However, scanning all fifteen iterations, no iteration:
- Adds an out-of-scope detection node or routing branch to the graph
- Implements any intent-classification logic (Gemini call, keyword check, or otherwise) to determine whether a question is answerable from `thelook_ecommerce`
- Adds a done criterion that tests this scenario
- Lists Scenario A through E in Iter 15 — none of the five e2e scenarios is an out-of-scope question test

The only use of `status="out_of_scope"` in the plan is for the AllPII guard (US-003 AC-005), which is a different failure mode. The traceability matrix's claim that AC-001 through AC-006 for US-001 are all covered is incorrect. AC-005 is unimplemented.

**Fix required**: One of the following before implementation begins:
1. Add an out-of-scope detection step (e.g., a `classify_intent` node between `START` and `rag_lookup` that uses Gemini or a heuristic to reject questions unrelated to `thelook_ecommerce`) to Iter 9 or Iter 11, with a corresponding done criterion and test. Add a Scenario F to Iter 15 for this path.
2. OR obtain explicit stakeholder sign-off that US-001 AC-005 is deferred to v2 and remove it from the MUST traceability matrix in Iter 15. The matrix must not claim coverage it does not have — a falsely green traceability test is worse than a known gap.

---

## MAJOR Issues

### MAJOR-1: Iter 11 (Full LLM Graph, L effort) has no risk flag and no rollback note

**Iteration**: 11

**Problem**: Iter 11 is the highest-complexity and highest-effort iteration in the plan (L, touching `graph.py` which already has 10 nodes from Iter 9, plus a new `prompts.py`, plus a new integration test file). It is the first iteration where a real `GeminiClient` is wired into the graph, the SQL retry loop is exercised end-to-end, and the ChromaDB write path is tested. It is also the iteration most likely to exceed its effort estimate or introduce regressions in routing logic that was verified with stubs in Iter 9.

Every other iteration that touches persistent state (Iters 5, 6, 14) has a Rollback field. Iter 11 has none. There is also no "risk flag" or "if this takes more than N days, escalate" guidance — the plan moves directly to Iter 12 with no checkpoint.

**Fix required**: Add a Risk/Rollback field to Iter 11 that covers at minimum:
- If `graph.py` is broken mid-iteration, the stub version from Iter 9 (which has passing tests) can be restored from version control — name the restore procedure explicitly.
- Call out that `tests/agent/test_graph_routing.py` from Iter 9 must continue to pass throughout Iter 11; if those routing tests regress, stop and fix before proceeding.
- Optionally, split the prompts.py work (SQL generation prompt, synthesis prompt, retry prompt template) into a named sub-task within Iter 11 so progress is trackable.

### MAJOR-2: String mismatch between plan and requirements for US-004 AC-004 will cause the acceptance criterion to fail

**Iteration**: 10

**Problem**: Requirements US-004 AC-004 specifies the exact string: `"No saved reports yet."` The plan's Iter 10 done criterion (and the string the tool is meant to return) is: `"No saved reports found."` These differ. Any implementer following the plan faithfully will implement the wrong string, causing US-004 AC-004 to fail in a requirements-driven test. The traceability matrix in Iter 15 maps US-004 to Iter 10, so this error is in the critical path of the traceability gate.

**Fix required**: Align the string in Iter 10's done criterion with the requirements-specified string: `"No saved reports yet."` (also check Iter 13's CLI done criteria for the same string — it currently says `"No saved reports found."` indirectly via the tool).

---

## MINOR Issues

### MINOR-1: Iter 2 effort label S is tight for 100% branch coverage over 13 parametrized tokens plus comment bypass combinations

**Iteration**: 2

**Problem**: Iter 2 (SQL Validator) is marked S effort. The done criteria require `--cov-fail-under=100` (100% branch coverage), 13 parametrized forbidden-token tests, comment-bypass combinations, case variations, empty input, and whole-token (not substring) edge cases. This is typically M-level test work for a pure function, not S. The risk is that an implementer scopes time for S and runs short on the branch coverage requirement.

**Fix required**: Consider relabeling Iter 2 as M. No structural change needed.

### MINOR-2: Iter 13 (CLI) has no done criterion for displaying a RAG hit indicator, which is required by US-001 AC-003

**Iteration**: 13

**Problem**: US-001 AC-003 (MUST) states: "the CLI display indicates a cache hit." Iter 13's done criteria cover: answer display, blank input, /help, /quit, KeyboardInterrupt, interrupt-resume flow, welcome screen, and no bare print(). None of the eight done criteria mention a RAG hit indicator in the CLI output. The traceability matrix maps US-001 AC-003 to Iters 9, 11, 13, 15 — the Iter 13 mapping is unsubstantiated.

**Fix required**: Add a done criterion to Iter 13: "When the graph returns `rag_hit=True` in state, the CLI output includes a visible cache-hit indicator (e.g., a `[cached]` label or similar rich formatting) alongside the answer (US-001 AC-003)." Add the corresponding test assertion.

### MINOR-3: Iter 14's "Depends on" field omits Iter 1, which is a real (not just transitive) dependency

**Iteration**: 14

**Problem**: Iter 14's "Depends on" field lists "Iterations 2, 6." The parallel execution map prose acknowledges that "ChromaDB client setup requires `Settings` from Iter 1; Iter 1 is implicitly a dependency." The word "implicitly" is load-bearing — if the dependency graph is used by tooling or a second implementer picking up Iter 14 in isolation, the missing Iter 1 entry could cause confusion. Iter 2 and 6 both depend on Iter 1, so the transitive guarantee holds in practice, but the "Depends on" field should be authoritative.

**Fix required**: Change Iter 14's "Depends on" to "Iterations 1, 2, 6" and remove the parenthetical note from the parallel execution map.

### MINOR-4: Requirements US-002 AC-006 contradicts LIMIT enforcement — implementer needs clarification

**Iteration**: 2

**Problem**: Requirements US-002 AC-006 states: "Given a valid SELECT query, when the validator passes it, then the query is forwarded to the BigQuery client unchanged (no silent modification by the validator)." However, the validator's documented behavior (US-002 AC-001 context, Iter 2 done criteria, tech-design Section 3) explicitly appends `\nLIMIT 1000` to queries lacking a LIMIT clause. That is a silent modification. The plan correctly implements LIMIT appending (which is the right behavior per all other evidence), but the AC-006 wording creates a potential test interpretation conflict: a strict reading of AC-006 would make a test that checks for LIMIT appending fail AC-006.

**Fix required**: The implementer should flag this to the product owner before writing the AC-006 test. The likely intent is "the validator does not modify the semantic logic of the query (no WHERE clause injection, no column removal, etc.)." A clarifying note in Iter 2's done criteria stating "AC-006 is interpreted as: no semantic modification; LIMIT appending is structural normalization and does not violate AC-006" would prevent ambiguity.

---

## Checklist Results

### Category 1: Completeness

| Check | Result | Evidence |
|---|---|---|
| Every module in tech-design Section 3 has a corresponding iteration | PASS | All 14 modules mapped: agent/graph.py (9,11,12), state.py (9), tools.py (10), prompts.py (11), bq/validator.py (2), bq/masker.py (3), bq/client.py (4), rag/retriever.py (6), reports/models.py+crud.py (5), observability/logger.py (7), config.py (1), cli.py (13), llm/gemini.py (8), scripts/seed_golden_bucket.py (14) |
| Every MUST user story has at least one iteration | PASS | All 11 MUST stories (US-001 through US-009, US-011, US-012) appear in the traceability matrix with at least one iteration |
| US-001 AC-005 (out-of-scope questions) has an implementation path | FAIL — BLOCKER | No graph node, no routing edge, no done criterion, no test for detecting and rejecting out-of-scope questions. Traceability matrix claims AC-001–006 covered but AC-005 is absent from all 15 iterations |
| Integration tests for MUST ACs in Iter 15 | FAIL — derived from BLOCKER-1 | Iter 15 traceability matrix claims US-001 AC-005 is covered; it is not. All other MUST ACs have traceable test coverage |
| Error states implemented, not deferred | PASS | BQ error, ChromaDB error, SQL validation failure, AllPIIError, logging failure, rate limit, delete-not-found all have explicit done criteria and test assertions in their respective iterations |

### Category 2: Ordering

| Check | Result | Evidence |
|---|---|---|
| Foundation iterations precede callers | PASS | Iter 1 (config) → Iters 2–8 (independent modules) → Iter 9 (skeleton) → Iters 10–15 (sequential) |
| No circular dependencies | PASS | Dependency graph is a DAG; traced all 15 edges, no cycles |
| Iter 9 depends on ALL of Iters 2–8 | PASS | "Depends on: Iterations 2, 3, 4, 5, 6, 7, 8" — all seven listed |
| Iter 10 depends on Iters 2, 3, 4, 5, 6 | PASS | "Depends on: Iterations 2, 3, 4, 5, 6" — all five listed; Iter 7 and 8 not needed directly by tools.py; Iter 8 is guaranteed complete before Iter 10 starts because Iter 9 required it |
| Iter 11 depends on 8, 9, 10 | PASS | "Depends on: Iterations 8, 9, 10" |
| Iter 12 depends on 11 | PASS | "Depends on: Iterations 9, 10, 11" (also correctly lists 9 and 10 for completeness) |
| Iter 14 can run after Iters 2+6 | PASS with note | Functionally safe due to transitive Iter 1 dep; "Depends on" field is incomplete (see MINOR-3) |

### Category 3: Iteration Size

| Check | Result | Evidence |
|---|---|---|
| No iteration touches more than 5 files | PASS | Maximum is 5 files (Iters 1, 5, 9). All others are 2–4 files |
| No iteration has S effort but M/L scope | PASS with note | Iter 2 is S but has 100% branch coverage requirement on 13-token parametrized suite — tight for S (see MINOR-1) |
| No iteration bundles unrelated concerns | PASS | All multi-file iterations bundle logically cohesive concerns (e.g., Iter 11 wires LLM into graph + adds prompts + tests that wiring) |

### Category 4: Test Coverage

| Check | Result | Evidence |
|---|---|---|
| Unit tests in same iteration as code | PASS | Every iteration's Files list includes a test file |
| Iter 5 uses real in-memory SQLite (not mocked) | PASS | "All tests use `sqlite:///:memory:`; no file is created on disk during the test run" — explicitly stated in Iter 5 done criteria |
| Iter 12 delete test uses `Command(resume=...)` | PASS | "drives the graph through the full interrupt-resume cycle for YES, non-YES, blank, and non-existent-ID cases" using in-memory SQLite |
| At least one negative test per module | PASS | All modules have at least one error-path or boundary test: empty input (Iter 2), AllPIIError (Iter 3), NotImplementedError (Iter 4), delete-non-existent (Iter 5), ChromaDB error non-fatal (Iter 6), unwritable dir (Iter 7), max-sleep exceeded (Iter 8), routing with wrong state (Iter 9), mutation SQL rejection (Iter 10), retry-exhausted (Iter 11), lowercase YES cancels (Iter 12) |
| Iter 15 traceability matrix covers all 11 MUST stories | PASS for 10 stories, FAIL for US-001 AC-005 | Matrix lists all 11 MUST stories; US-001 row claims "AC-001 through AC-006" but AC-005 has no implementation — matrix is incorrect for that cell |

### Category 5: Risk & Rollback

| Check | Result | Evidence |
|---|---|---|
| Iter 5 has rollback note | PASS | "delete `data/retail_agent.db`" |
| Iter 6 has rollback note | PASS | "delete `data/chroma/`" |
| Iter 14 has rollback note | PASS | "delete the directory at `settings.chroma_persist_dir`" |
| Iter 9 (skeleton) is low-risk (no production state) | PASS | "all ten nodes are registered as stub implementations (each returns state unchanged)" — confirmed no production state touched |
| Iter 11 (full LLM graph) has rollback note or risk flag | FAIL — MAJOR | No rollback, no risk flag, no escalation guidance for the highest-complexity L-effort iteration |

### Category 6: Assumptions & Blockers

| Check | Result | Evidence |
|---|---|---|
| Iter 1 is immediately startable | PASS | Depends on nothing; all env vars are placeholders defined within the iteration itself |
| No iteration assumes a file not created in a prior iteration | PASS | All cross-iteration file references trace to earlier iterations; checked Iters 10, 11, 14 specifically |
| All env vars documented in `.env.example` (Iter 1) | PASS | Iter 1 lists all five env keys; remaining Settings fields have defaults and are optional overrides; done criterion includes parity test |
| Iter 14 can run independently after Iters 2+6 | PASS with note | Transitively safe; Iter 1 implicit dep acknowledged in prose but not in "Depends on" field (see MINOR-3) |

---

## What Looks Good

**Ordering and parallelism are well-structured.** The parallel block (Iters 2–8 all independent after Iter 1) is correctly identified and the synchronization point at Iter 9 is clean. This design allows two implementers to cut elapsed time nearly in half, and the plan makes this explicit with the dependency map.

**Test discipline is strong throughout.** Every iteration includes tests in the same iteration as the code — no deferred testing. Coverage thresholds are specified per iteration (100% for the validator, 90% for most modules, 85% for tools, 80% end-to-end). The use of real in-memory SQLite in Iters 5 and 12 instead of mocked DB is the right call and is explicitly called out.

**Error paths are first-class citizens in done criteria.** Nearly every iteration's done criteria list at least one negative test: empty input, unwritable directory, ChromaDB raising, max retries exhausted, AllPIIError, deletion of non-existent ID, BQ error on both attempts. This is not an afterthought.

**The interrupt-resume flow is correctly specified.** Iter 12 specifies `Command(resume=...)`, in-memory SQLite, and tests for lowercase YES (should cancel), blank input (should cancel), and non-existent ID (should return immediately without interrupt). This matches LangGraph's actual semantics, not a mock of them.

**Rollback notes on all three persistence-modifying iterations.** Iters 5, 6, and 14 each have clear, actionable rollback instructions. The instructions correctly identify that `create_all` is idempotent and that ChromaDB can be reset by deleting the directory.

**The end-to-end scenario coverage in Iter 15 is comprehensive for the implemented paths.** Scenarios A (RAG hit), B (RAG miss + SQL generation), C (delete round-trip with YES and non-YES), D (AllPII guard), and E (retry-exhausted) cover the five most important observable behaviors. The five-scenario structure would catch most integration-level regressions.

**The traceability matrix approach (Iter 15) is sound.** Asserting that every MUST AC maps to a named test function — not just documentation — is the right mechanism. This makes the traceability verifiable at every `pytest` run rather than manually audited.
