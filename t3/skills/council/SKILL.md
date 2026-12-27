---
name: council
description: >-
  Convene a cross-provider 3-model T3 Code flagship council (Google, Anthropic,
  and OpenAI, resolved live from orchestrator_capabilities) via parallel
  delegate_task subagents, then deliver a verified, domain-adapted synthesis.
  Use when the user asks for a council, multi-model second opinion, or parallel
  analysis of either engineering/systems work (audits, architecture, debugging,
  infra, plans) or real-world/life decisions (career, finances, purchases,
  prioritization, "should I...", weighing options). Do not trigger for ordinary
  single-agent coding or chat tasks unless requested.
metadata:
  short-description: Cross-provider 3-model council for systems and life decisions
---

# Council

Run a 3-provider cross-model council in parallel via T3 Code's `delegate_task`, verify consequential claims, and synthesize one crisp, decision-ready response.

## 0. Scope & Harness Check

- Invoke only when the user asks for a council, multi-model review, or second opinion.
- If T3 Code's `orchestrator_capabilities` / `delegate_task` (and ACP fallback) are unavailable (e.g., standalone Claude, Codex, or Gemini CLI), tell the user a true cross-provider council requires T3 Code. Do **not** silently fake it with same-provider subagents unless the user explicitly agrees (and label it single-provider).

## 1. Preflight & Live Roster Resolution

1. **Inspect capabilities once:** Call `orchestrator_capabilities` once per thread before the first `delegate_task`.
2. **Resolve 3 distinct seats dynamically** (unless the user overrides providers, models, or options):
   - Default providers: `antigravity`, `claudeAgent`, `codex`.
   - For each enabled provider (`canRunChildTask: true`), select its unique runnable `"favorite": true` flagship model (skip mini/lite/flash models unless requested).
   - Read each selected model's exact reasoning/effort option ID from its `options` schema (e.g., `thought_level`, `effort`, `reasoningEffort`) — never guess keys.
3. **Depth tier (user-controlled):**
   - **Standard (default):** `high` reasoning/effort, 1 round.
   - **Deep** *(only when the user asks for `deep`, `max`, `thorough`, or `debate`)*: highest advertised tier per seat (`xhigh`/`max`) + optional Round 2 rebuttal.
4. **Strict no-silent-swap:** Explicit user selections always win. If any requested or default provider is disabled/missing, a favorite is absent/ambiguous, or a requested option is unsupported, **stop and report the exact constraint** and ask how to proceed. Never silently substitute, downgrade, or double-book one provider.
5. **Announce the resolved roster** in one line (provider, model ID, reasoning option & level) when launching and in the synthesis header.

## 2. Mode & Readiness Check

Classify the prompt into one of three modes:
- **Systems:** Codebase audits, architecture, debugging, infra, plans, security/edge-case reviews. Pin exact file paths, diffs/commits, configs, and constraints so all 3 seats inspect identical ground truth.
- **Decision (Life / Real-World):** Career, research, financial, purchasing, or personal trade-offs. Ask **at most 3 crisp questions** *only* when missing facts or values (goals, budget, timeline, non-negotiables, alternatives) would actually flip the recommendation. If context is rich or the user says "just go", state explicit assumptions and dispatch immediately. Minimize unnecessary sensitive PII in delegate briefs.
- **Hybrid** *(e.g., build-vs-buy, hardware purchase)*: Use **Decision** synthesis structure with **Systems** factual verification rigor.

## 3. Parallel Launch & Delegate Brief

1. **Launch all 3 seats in parallel in one turn** via `delegate_task` (`mode: "async"`, `isolation: "shared"` read-only by default; use `isolation: "worktree"` only if the user explicitly requested parallel code edits). Use clear titles (`Council — <Model Label>`) and an appropriate `role`.
2. **Wait reactively:** Follow `next` and end your turn to wait for completion wakeups. Never poll `task_status` or sleep.

### Brief Contract (Every Seat)
- **Self-contained & neutral:** Delegates see no parent history — include the full question, files/facts, and constraints. Strip the parent's hunch and loaded wording so seats are not anchored.
- **Anti-sycophancy & brevity:** Instruct each seat to do the work itself (no nested subagents), challenge a flawed premise first, separate verified facts from inferences/assumptions, skip recaps/flattery, ban bare `"it depends"` (require the exact flip condition), and cap output at **~400–600 words**.
- **Independent full answer + light secondary emphasis:** Every seat answers the *entire* question independently (never assign predetermined conclusions), plus one secondary angle (not tied to a fixed provider):

| Emphasis | Systems | Decision / Hybrid |
| :--- | :--- | :--- |
| 1 | First principles, architecture & correctness | Strongest affirmative case & upside |
| 2 | Failure modes, edge cases, security & ops | Pre-mortem, downside & irreversibility |
| 3 | Simpler alternatives, maintenance & migration | Opportunity cost, status quo & overlooked options |

- **Required handoff format:**
  - *Systems:* (1) Verdict (1–2 sentences); (2) Findings with concrete evidence (`path:line` or command), `[verified]`/`[inference]`, and `Critical | High | Medium | Low`; (3) Strongest counterargument & what would change the verdict; (4) Verification & recommended next action.
  - *Decision / Hybrid:* (1) Committed recommendation + coarse confidence (`low/med/high`) + exact flip conditions; (2) Top 2–4 options steelmanned (incl. status quo or unlisted Option C); (3) Cruxes (the 1–3 facts or values that decide it); (4) Reversibility (`one-way` vs. `two-way door`) & 12–18 month pre-mortem; (5) Cheapest test/move to cut uncertainty.

## 4. Verify, Optional Round 2 & Synthesize

1. **Evidence over votes:** Treat `3/3` agreement as descriptive signal, not proof — models share blind spots. Directly verify consequential factual claims before elevating them, especially `1/3` P0/P1 catches, contested splits, and checkable external specs/prices/rules. Label claims `Verified`, `Unverified`, or `Refuted` (footnote disproven hallucinations briefly).
2. **Facts vs. values:** Resolve factual splits by checking; surface value splits cleanly for the user without mushy compromise. Keep any parent-added opinion in a separate **Parent note** (not a 4th vote).
3. **Partial failures:** If a seat errors or times out, disclose it explicitly (`2-seat council; <seat> failed: <reason>`), synthesize surviving seats, and offer to retry.
4. **Optional Round 2 (default = 1 round):** Run **at most 1 rebuttal round** only in **Deep** mode or on an unresolved *analytical* split for an irreversible decision (never to debate user values). Launch fresh parallel `delegate_task`s with the original brief + **anonymized** peer arguments (`Seat A` / `Seat B`, no brand names), capped at **≤250 words**: *What changed your mind? What objection do you still reject? What single crux remains?*

### Output Templates

**Systems Mode**
1. **Executive Verdict** — Bottom line (2–4 sentences), resolved roster, and consensus (`3/3` vs split).
2. **Prioritized Plan (`P0`–`P3`)** — Omit empty tiers. Include evidence, council support, and verification tag. A verified `1/3` P0/P1 catch outranks a `3/3` P2/P3 item.
3. **Key Disagreements & Trade-Offs** — Genuine divergences + recommended resolution.

**Decision / Hybrid Mode** *(no P0–P3 tiers; no invented numeric scores)*
1. **Bottom Line** — Conditional commitment (*"Do A unless X, then B"*), resolved roster, and council split.
2. **Options Comparison** — Compact table: `Option | Core Upside | Key Risk / Cost | Reversibility | Support`.
3. **The Cruxes & Assumptions** — The 1–3 deciding variables/values and any assumptions to confirm.
4. **Pre-Mortem, Blind Spots & Strongest Dissent** — High-downside warnings and the best minority case.
5. **Next Moves** — Cheapest reversible tests/checks + concrete commit/abort criteria.

## 5. Follow-Through

- **Analysis, review, planning, or life decisions:** Deliver the synthesis and stop (mention `t3_thread_send` if the user wants to keep chatting with one specific seat).
- **Implementation tasks:** Execute only within existing authorization — a council recommendation never overrides approval boundaries or executes irreversible/consequential actions without explicit user confirmation.
