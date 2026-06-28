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
| Does it cut Opus tokens on **bulky** one-shot tasks? | **Raw tokens: YES, −34% to −51% (measured, deduped). But the delta is almost all cache-read, so under a cache-discounted weekly cap it shrinks to ≈0 (−9% / +4%). Verdict hinges on the cap's unknown cache weighting.** |
| Does it save on **trivial** one-shot tasks? | **NO — flat-to-worse (fixed boot tax dominates; delegation adds a worker).** |
| Where is the saving largest & most robust? | **Long interactive sessions against the Opus weekly cap. Headless one-shot is the worst case.** |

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
   the spawn) = **0**, and Opus output was lower than control (deduped: D1 984 vs 1,456; D2
   889 vs 1,245). Opus delegated and relayed — it did not redo the file work. This was the
   user's explicit worry ("分配给 Haiku 之后 Opus 自己还写一大堆") — confirmed NOT happening.
3. **Hard tier protected.** H1/H2 (concurrency reasoning) and X1 (audit) correctly stayed on
   Opus — the router never misrouted a hard task down. Quality-first behavior holds.

## How much Opus token does delegation actually save? (measured, deduped)

Measured directly from the on-disk transcripts of the two delegated tasks, treatment (router
ON) vs control (`QUOTA_ROUTER_OFF=1`), summing `message.usage` **once per unique `message.id`**.
(The JSONL repeats each assistant message's usage across its split content blocks; naive
line-level summing over-counts ~1.4–1.5×. An independent **codex** re-tally caught this — the
earlier "−71% / −51%" figures were the inflated record-level numbers. Deduped is the
billing-correct unit: the API charges each response once.)

| task | arm | uniq msgs | input | cache_create | cache_read | output | **total** |
|---|---|--:|--:|--:|--:|--:|--:|
| D1 | treatment | 2 | 17,424 | 37,460 | 113,339 |   984 | **169,207** |
| D1 | control   | 4 | 17,324 | 28,456 | 298,204 | 1,456 | **345,440** |
| D2 | treatment | 2 | 17,418 | 37,165 | 113,339 |   889 | **168,811** |
| D2 | control   | 3 | 17,051 | 27,009 | 209,940 | 1,245 | **255,245** |

- **Raw token saving (all token types weight 1): D1 −51%, D2 −34%.** Real and material.
- **Mechanism confirmed.** Control runs *more* Opus turns (D1 4 vs 2, D2 3 vs 2) because Opus
  greps the files itself; each extra turn re-reads the cached context, so **90–97% of the
  treatment→control gap is `cache_read`**. Delegation removes Opus turns → removes those
  cumulative cache reads. (Per-turn cache_read is ~53–88k and *grows* with context — it is
  **not** a flat 150–170k "prefix per turn"; the win comes from turn *count*, not a fixed prefix.)
- **But the saving is fragile to how the cap counts cached input — because it's almost all
  `cache_read`,** the cheapest token type. If the weekly Opus cap discounts cached input the
  way dollar billing does (`cache_read ×0.1`, `cache_create ×1.25`), the same data nets only
  **D1 −9%, D2 +4% (flat-to-worse)**. We do **not** know Anthropic's weekly-cap weighting for
  cached input, and that single unknown swings the verdict. **Treat −51% / −34% (raw) and
  −9% / +4% (cache-weighted) as the two honest bounds.**
- Caveats: **n = 2** delegated tasks, headless one-shot; the Haiku worker's own ~15k tokens are
  logged in a *separate* subagent transcript (excluded above) but draw on Haiku's separate,
  more generous pool; and the cache-order confound below makes the *weighted* number
  pessimistic for treatment (it ran first → paid the expensive `cache_create`).

### The dollar A/B is still confounded by cache-warming order

Treatment always ran first, so it paid cache **creation**; control ~15s later rode the warm
cache (cache **read**, ~1/12 the price). Proof:

```
run            cache_CREATE   cache_READ   cost$
I1_treatment   152,102        60,435       1.05
I1_control      26,712       272,090       0.46   ← rode the warm cache
X1_treatment   176,148       120,870       1.00
X1_control      72,298       226,678       0.51   ← rode the warm cache (and X1 wasn't even delegated)
```

X1 treatment cost 2× its control while being **not delegated at all** — same fingerprint, so
the "treatment costs 2×" pattern is run-order, not the router. Treatment-vs-control *dollars*
in this matrix are not a usable cost signal. (This confound also *under*-states the deduped
token saving above, since it inflates treatment's expensive `cache_create`.)

### A fixed Opus "boot tax" is why *trivial* one-shot tasks save ~0

Each fresh `claude -p` pays ~247k–330k Opus input tokens (system prompt + tool defs +
CLAUDE.md/memory) *before any task runs*; Opus **output** is <1% of that (I1 0.38%, D1 0.60%).
On a trivial task there is almost no intermediate file-work to offload, so delegation cannot
touch the boot and **adds** a ~15k Haiku worker → nets flat or worse. The measured saving
above only appears when the task is genuinely **bulky** (many file reads / long intermediate
output) so that removing Opus turns removes real `cache_read`.

### The crossover never exercised large-content delegation

The judge classified the audit/count task (X1) as **sonnet → action `none`** (not
delegate-eligible; `delegate_tiers=["haiku"]`), so both arms ran identically on Opus. Correct
for quality (audits shouldn't be blindly offloaded), but it means the biggest-content case was
never delegated here.

## Where the router pays most

The binding constraint for a Max subscriber is the **weekly Opus cap (Opus tokens)**, not
dollars. The measured win above is real in raw tokens, and is **largest & most robust in long
interactive sessions**, where two effects compound and are *order-independent*:

- The ~250k boot is paid **once** and amortized over many turns (headless re-pays it every
  prompt → headless one-shot is the worst case and *understates* the router).
- A worker that reads 30k of files keeps that 30k **out of Opus's context permanently**; over
  20 turns that is hundreds of k of Opus cache-read never charged against Opus — and this part
  does **not** depend on run order.

**Bottom line:** dispatch real & quality-safe = proven. Opus-token saving on bulky tasks =
real in raw tokens (**−34% to −51%, deduped, n=2**) but **almost entirely `cache_read`**, so
its true weight against the weekly cap is unknown — anywhere from ~half down to ~0 depending
on how the cap counts cached input. Honest headline: **a real token-shape win, not a
guaranteed quota win.**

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

The deduped token table above was computed by summing `message.usage` per unique `message.id`
over the four D1/D2 transcripts, and **independently re-derived by codex** (`codex-cli 0.128.0`,
brief in `scratchpad/codex_verify_savings.md`, verdict in `scratchpad/codex_verdict.txt`).
codex confirmed the raw record-level numbers, flagged the duplicate-`message.id` over-count,
and ruled the saving **"holds-with-caveats"** (raw −51% / −34%; cache-weighted −9% / +4%).
