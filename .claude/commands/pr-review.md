---
description: Fast, focused review of the current diff — code quality + security, with a human gate on blocking findings
---

Run the PR Review workflow described in `ai/workflows/pr-review.md`, using the binding rules from `ai/agents.md` (Binding Strategy section). Follow these steps in order — do not skip the gate.

## 1. Scope the diff

Run `git diff` against the base branch (default `main`, or the branch named in `$ARGUMENTS` if given). If the diff is empty, tell the user there's nothing to review and stop.

Classify what changed:
- BigQuery tool or SQL generation logic touched?
- PII masking or security layer touched?
- ChromaDB / Golden Bucket retriever touched?
- New dependencies added (`requirements.txt` diff)?
- Tests-only change?

## 2. Run the reviews

Always run:
- `Agent(subagent_type: "reviewer")` — scope it to the current diff only. Flag: (a) consistency with existing patterns, (b) SQL injection risk if BQ tool changed, (c) PII masking completeness if data layer changed.

Conditionally run, in parallel with the above, when security-sensitive files changed (BQ tool, PII masking, auth, config):
- `Skill(skill: "security-review")`

Skip the security pass for tests-only or docs-only diffs.

## 3. Aggregate

Merge the two reports. Deduplicate overlapping findings. Rank by severity (CRITICAL/HIGH/MEDIUM/LOW).

## 4. Human gate

If there are any HIGH or CRITICAL findings, use `AskUserQuestion`:
- Option 1: "Approve suggested fixes"
- Option 2: "Use different approach" (free text)
- Option 3: "Accept risk — override" (logs to `docs/decisions.md` with reason)

If only MEDIUM/LOW findings: report without gating.

## 5. Output

```markdown
## PR Review

**Overall**: APPROVED / CHANGES REQUESTED

### Must Fix (HIGH/CRITICAL)
- `file:line` — issue — proposed fix

### Should Fix (MEDIUM)
...

### Consider (LOW)
...

### Good
...
```
