---
description: Fast-path fix for a P1 production issue — minimal blast radius, skips the design phase entirely
---

Run the Hotfix workflow described in `ai/workflows/hotfix.md`. Issue: `$ARGUMENTS`

This is the fast path — skip requirements/design/planning entirely. Speed and minimal blast radius over process.

## 1. Rapid triage (target: under 5 minutes)

Answer inline, no doc file, no subagent unless root cause is genuinely unclear:
1. Is this actually P1 (agent broken / data returned incorrectly / PII leaked)? If not, tell the user to use `/sdlc` instead and stop.
2. What is the single smallest change that restores correct behaviour?
3. What's the rollback plan if the fix makes it worse?

If root cause isn't obvious, spawn one `Agent(subagent_type: "general-purpose")` with `ai/skills/debugger.md` as context, scoped to triage only.

## 2. Minimal fix

Implement directly — no subagent delegation for a true P1. Rules:
- Change the minimum number of lines
- No refactoring alongside the fix
- No new dependencies
- Add exactly one regression test for the exact failure

## 3. Express review

Self-check before calling done:
- [ ] Fix targets root cause, not just symptom
- [ ] PII masking still intact (if data layer touched)
- [ ] SQL still SELECT-only (if BQ tool touched)
- [ ] Existing tests still pass — run them
- [ ] Rollback is possible

## 4. Report, don't auto-deploy

Summarize the fix and ask the user whether to commit now or hold. Never push automatically.

## 5. Post-incident

After confirmed fix, tell the user to run `ai/workflows/bug-hunt.md` for a full root-cause writeup — the hotfix is a band-aid by design.
