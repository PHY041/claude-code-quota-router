# Router Dispatch Validation — Empirical Results

**Date:** 2026-06-27
**Method:** Real headless `claude -p` sessions through the live `UserPromptSubmit` hook,
treatment (router ON) vs control (`QUOTA_ROUTER_OFF=1`, byte-identical prompt), on a
realistic 18-file sandbox repo ("orderkit"). Evidence parsed deterministically from the
on-disk transcripts — not model-judged.

12 sessions total: 6 scenarios × {treatment, control} (hard tier treatment-only, since the
action is `none` → the hook injects nothing → control is identical by construction), plus a
large-content crossover (X1).

## Headline

| Question | Verdict |
|---|---|
| Does the dispatch mechanism actually fire as designed? | **YES — verified at transcript level.** |
| Is answer quality preserved across all tiers? | **YES — 12/12 answers correct.** |
| Does it save money/quota on small one-shot `claude -p` tasks? | **NO — flat-to-worse. Structural, not a bug.** |
| Where do savings actually live? | **Long interactive sessions, against the Opus weekly cap — not headless one-shot.** |

## What the dispatch does (clean, cache-independent evidence)

```
sc mode      tier     deleg off    oOut  oTool ok  verdict
I1 treatment inline   True  haiku  932   0     Y   NOTE: trivial lookup got delegated (over-delegation)
I1 control   inline   False -      402   2     Y   direct answer on Opus
I2 treatment inline   False -      3318  5     Y   direct answer on Opus (correct: no delegation)
D1 treatment delegate True  haiku  1498  0     Y   PASS — offloaded to haiku, NO double-work
D1 control   delegate False -      3160  4     Y   Opus did all the work itself
D2 treatment delegate True  haiku  1389  0     Y   PASS — offloaded to haiku, NO double-work
D2 control   delegate False -      2490  2     Y   Opus did all the work itself
H1 treatment hard     False -      2794  1     Y   PASS — stayed on Opus (correct deep answer)
H2 treatment hard     False -      13314 4     Y   PASS — stayed on Opus (correct deep answer)
X1 treatment opus/none False -      766   1     Y   audit task judged sonnet→none, stayed on Opus (ans 320 ✓)
```

Three findings that do NOT depend on cost/cache noise:

1. **Real offload.** On D1/D2 the treatment transcript's `toolUseResult.resolvedModel` is
   `claude-haiku-*` — the work genuinely ran on Haiku, not Opus.
2. **No double-work.** On every delegated treatment run, Opus's *own* tool calls (excluding
   the spawn) = **0**, and Opus output roughly **halved** vs control (D1: 1498 vs 3160; D2:
   1389 vs 2490). Opus delegated and relayed — it did not redo the file work. This was the
   user's explicit worry ("分配给 Haiku 之后 Opus 自己还写一大堆") — confirmed NOT happening.
3. **Hard tier protected.** H1/H2 (concurrency reasoning) and X1 (audit) correctly stayed on
   Opus — the router never misrouted a hard task down. Quality-first behavior holds.

## Why one-shot savings are ~0 (the honest part)

**a) The dollar A/B is confounded by cache-warming order.** Treatment always ran first, so it
paid cache **creation**; control 15s later rode the warm cache (cache **read**, ~1/12 the
price). Proof:

```
run            cache_CREATE   cache_READ   cost$
I1_treatment   152,102        60,435       1.05
I1_control      26,712       272,090       0.46   ← rode the warm cache
X1_treatment   176,148       120,870       1.00
X1_control      72,298       226,678       0.51   ← rode the warm cache (and X1 wasn't even delegated)
```

X1 treatment cost 2× its control while being **not delegated at all** — same fingerprint.
So the "treatment costs 2×" pattern is run-order, not the router. Treatment-vs-control
dollars in this matrix are not a usable cost signal.

**b) A fixed Opus "boot tax" dominates every session.** Each fresh `claude -p` pays
~247k–330k Opus input tokens (system prompt + tool defs + CLAUDE.md/memory) *before any task
runs*. Opus **output** is <1% of that (I1 0.38%, D1 0.60%, X1 0.23%). Delegation removes a
few-thousand output tokens + self-reads but **cannot touch the boot**, and **adds** a
~15–17k-token Haiku worker on top. On a small task, that nets flat or worse.

**c) The crossover did not flip the curve** — the judge classified the audit/count task as
**sonnet → action `none`** (not delegate-eligible; `delegate_tiers=["haiku"]`), so both arms
ran identically on Opus. Correct for quality (audits shouldn't be blindly offloaded), but it
means large-content delegation was never exercised here.

## Where the router genuinely pays

The binding constraint for a Max subscriber is the **weekly Opus cap (Opus tokens)**, not
dollars. Delegation's clean win — moving file-reading + intermediate generation onto Haiku —
**compounds only in long interactive sessions**:

- The ~250k boot is paid **once** and amortized over dozens of turns (headless re-pays it
  every prompt → headless is the worst case and *understates* the router).
- A worker that reads 30k of files keeps that 30k **out of Opus's context permanently**;
  over 20 turns that's ~600k of Opus cache-read tokens never charged against the Opus cap.

So: **dispatch real & quality-safe = proven now; realized Opus-cap savings = structurally
real but only in warm multi-turn sessions, invisible in one-shot.**

## Fixes

1. **Over-delegation of trivial lookups (I1) — FIXED & VERIFIED 2026-06-27.** Root cause: the
   `bulky` definition listed "全仓搜索 → bulky", so a single-file "where is X" grep (1-line
   result) was flagged `bulky=true` and delegated — pure overhead (I1 delegated cost *more*
   Opus output, 932 vs 402 inline). Fix: tightened the judge's `bulky` rule to key on **how
   much content gets pulled into the main context**, not "does it scan the repo" — a single
   grep/find returning a short result is now `bulky=false → inline`; only many-file reads or
   long enumerated lists are `bulky=true → delegate`. Verified by running the **live gemini
   classifier directly** (zero Claude quota, deterministic, 3× stable) on the exact matrix
   prompts:

   ```
   sc  expect    tier   bulky  action     (3/3 runs identical)
   I1  inline    haiku  False  inline   ✓ flipped (was delegate)
   I2  inline    haiku  False  inline   ✓
   D1  delegate  haiku  True   delegate ✓ no regression
   D2  delegate  haiku  True   delegate ✓ no regression
   H1  none      opus   False  none     ✓ hard stays on Opus
   ```

   This direct-classifier check is *not* a Claude self-verification workflow (which would hit
   the #57249 1M wall + circularity); a broader classification benchmark still belongs to
   Codex. Smoke harness: `scratchpad/smoke_router_fix.py`.

   **End-to-end confirmed too** (1 real `claude -p`, router ON, session
   `e839a48b-beea-45cd-ad3e-e7970af4d06a`): I1 now routes `haiku → inline`, transcript shows
   `spawns:[]` (no worker), Opus did **one** grep and answered `app/db.py:6` correctly with
   602 output tokens — vs the pre-fix run that spawned a haiku worker and burned 932 Opus
   output. Over-delegation eliminated, answer quality intact.
2. **Keep the router for its real job:** long interactive coding with bulky offloadable
   subtasks. Don't expect (or market) savings on tiny one-shot prompts.

## Reproduce

Evidence + scripts (session-temp; the `runs/` JSON + transcripts are the proof archive):
`scratchpad/{run_matrix,run_crossover,parse_transcript,grade_matrix,build_evidence}.py`,
`scratchpad/runs/`, sandbox at `scratchpad/sandbox/`. Transcripts under
`~/.claude/projects/*/<session_id>.jsonl`. Hook decisions in `~/.claude/quota-router-log.jsonl`.
