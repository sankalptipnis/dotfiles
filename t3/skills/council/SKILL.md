---
name: council
description: >-
  Convene a 3-model T3 Code council — Gemini 4 Neon, Claude Opus 5.5, and
  GPT-6.2 Astra (all on high reasoning/effort) — via parallel delegate_task
  subagents, then synthesize their findings into a prioritized summary ranked
  by importance and impact. Use when the user asks for a council, multi-model
  second opinion, or parallel multi-agent analysis of a decision, bug, design,
  plan, or codebase question. Do not trigger for ordinary single-agent coding
  tasks unless requested.
metadata:
  short-description: Run a 3-model council (Neon, Opus 5.5, Astra 6.2 on high) and rank findings
---

# Council

Run a 3-agent cross-provider council in parallel via T3 Code's `delegate_task`, collect each agent's structured report, and synthesize a single response ordered by priority and importance.

## 1. Council Roster (Default)

Unless the user explicitly overrides the models or settings, always convene these exact 3 agents, all on `high`:

| Seat | Display Name | `providerInstanceId` | `model` | `target.options` |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Gemini 4 Neon** | `antigravity` | `gemini-4-neon` | `{"thought_level": "high"}` |
| 2 | **Claude Opus 5.5** | `claudeAgent` | `claude-opus-5-5` | `{"effort": "high"}` |
| 3 | **GPT-6.2 Astra** | `codex` | `gpt-6.2-astra` | `{"reasoningEffort": "high"}` |

## 2. Preflight & Parallel Launch

1. **Check capabilities once**: Call `orchestrator_capabilities` once in the thread before the first `delegate_task` to confirm all 3 providers, models, and option keys are available.
   - If any of the 3 providers or models is unavailable or unauthenticated (for example, `canRunChildTask: false`), **report the exact constraint to the user immediately** and ask how they want to proceed. Do **not** silently swap models, lower effort, or fall back to native subagents.
2. **Launch all 3 in parallel in a single turn** using `delegate_task` with `mode: "async"` (and `isolation: "shared"` by default; use `isolation: "worktree"` only if the user explicitly asks the council to edit code in parallel):
   - Set `target` for each seat to the exact `providerInstanceId`, `model`, and `options` in the roster table above.
   - Set an appropriate `role` (`research`, `review`, `design`, `test`, `implementation`, or `general`) and clear `title` (e.g., `Council — Gemini 4 Neon`, `Council — Claude Opus 5.5`, `Council — GPT-6.2 Astra`).
3. **Wait reactively**: Follow the `next` guidance returned by `delegate_task` and end your turn to wait for completion notifications. Do **not** poll `task_status` or sleep in a loop. Once woken with results available, read each completed delegate's summary.

### Subagent Brief Rules

Each delegate's `task` prompt must:
- Be completely self-contained (delegates do not see parent conversation history): include the full task, relevant file paths/context, and any constraints.
- Have each model tackle the full task independently (if the user specified 3 distinct lenses or sub-questions, assign one per seat).
- Instruct the child to **do the work itself and not spawn nested subagents**.
- Default to **read-only / non-mutating** work (`isolation: "shared"`) so parallel agents never stomp on each other's edits. Only allow file edits if the user explicitly asked for parallel implementation (in which case use `isolation: "worktree"`).
- Require this concise structured handoff back to the parent:
  1. **Verdict / Core Recommendation** (1–2 sentences)
  2. **Findings & Proposals** — each with concrete evidence (file paths/lines, command output, or reasoning), impact/severity (`Critical | High | Medium | Low`), and key assumptions
  3. **Risks, Edge Cases & Counterarguments**
  4. **Recommended Next Actions**

## 3. Synthesize by Priority and Importance

Once all 3 delegates return (if one fails or errors out, note the failure explicitly rather than silently dropping it), do **not** paste raw dumps from each agent. Deduplicate overlapping points, verify contested factual claims directly when quick to check, and deliver one unified synthesis ordered strictly from highest to lowest priority:

### Required Output Structure

1. **Executive Verdict**
   - Clear bottom-line answer or recommended path (2–4 sentences), stating whether the council reached consensus (`3/3`) or split.

2. **Prioritized Summary & Action Plan** *(strictly ordered highest → lowest; omit empty tiers)*
   - **P0 — Critical (Act First)**: Blockers, severe correctness/security/data-loss risks, or foundational decisions that invalidate downstream work.
   - **P1 — High Importance**: Primary recommendations, major improvements, or highest-leverage actions.
   - **P2 — Medium Priority**: Worthwhile secondary improvements, refactors, or follow-ups.
   - **P3 — Low / Optional**: Minor polish or nice-to-have observations.
   - For every item, state **what matters and why**, include **concrete evidence**, and tag **council support by model** (e.g., `3/3 — Neon, Opus 5.5, Astra 6.2`, `2/3 — Neon, Astra 6.2`, or `1/3 — Opus 5.5`).
   - **Never bury a critical minority catch**: A single model spotting a real P0/P1 risk outranks a unanimous P2/P3 observation.

3. **Key Disagreements & Trade-offs**
   - Highlight where Neon, Opus 5.5, and Astra 6.2 diverged, why they disagreed, and your recommended resolution (or the specific decision needed from the user).

## 4. Follow-Through

- **Analysis, review, research, or planning tasks**: Deliver the prioritized synthesis and stop.
- **Implementation tasks**: Present the prioritized synthesis concisely, then execute the winning plan directly—only pause to ask the user if an unresolved P0 trade-off materially changes the outcome.
