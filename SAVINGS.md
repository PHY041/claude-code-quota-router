# How much quota does this actually save? (per-day token math)

Short answer for a typical dev day (**40 prompts**, dev-realistic mix, on an
`opus[1m]` session like the author's): **≈ 1.2M Opus-equivalent tokens saved per
day** — about **8.4M/week, 36M/month**. The headroom rises to **1.62M/day** once
Sonnet delegation is unblocked (see *Two regimes*). All numbers below come from
the same cost model the [benchmark](benchmark/) validated, and you can print your
**own** real number any time with `stats.py`.

## The unit: Opus-equivalent tokens (OTE)

Comparing raw token counts across tiers is meaningless — a Haiku token and an
Opus token don't cost the same slice of your Max quota. So we measure everything
in **Opus-equivalent tokens (OTE)**: `1 OTE = the quota cost of 1 Opus token`.

Relative per-token cost (Anthropic mid-2026): **haiku 1× · sonnet 3× · opus 5×**.

When a task that *would* have run on Opus is delegated down instead, it saves the
difference, expressed as a fraction of the Opus cost:

| Delegated to | Saves per task (of E) | Why |
|---|---:|---|
| haiku  | **0.8 · E** | `(5−1)/5` |
| sonnet | **0.4 · E** | `(5−3)/5` |
| opus (not delegated) | 0 | ran on Opus anyway |

`E` = average tokens per task. Default **75,000** (a Claude Code turn with file
reads, tool calls, and a reply). Tune it in `~/.claude/model-router.json`
(`est_tokens_per_task`) or `stats.py --tokens`.

**Daily savings formula:**

```
OTE_saved_per_day = prompts_per_day × E × rate
rate              = 0.8·(haiku share that delegates) + 0.4·(sonnet share that delegates)
```

The router only ever routes **down** and never silently under-routes (benchmark
under-route rate: **0/180**), so there is no "redo on Opus" cost eating into this
— the savings are net.

## Two regimes (this is the honest part)

`rate` depends on **which tiers actually delegate**, controlled by
`delegate_tiers`:

- **This machine today — `opus[1m]`, `delegate_tiers: ["haiku"]`.** A Sonnet-pinned
  subagent inherits the parent's `[1m]` flag and fails (upstream
  [#57249](https://github.com/anthropics/claude-code/issues/57249)), so Sonnet-tier
  prompts fall through to Opus and save nothing. Only Haiku delegates →
  `rate = 0.8 · haiku_share`.
- **Ceiling — both tiers delegate** (standard-context Opus, or after #57249 is
  fixed and you set `["haiku","sonnet"]`) → `rate = 0.8·h + 0.4·s`.

`stats.py --project` reads your real `delegate_tiers` and reports the regime you're
actually in; add `--all-tiers` to see the ceiling.

## Sensitivity — OTE saved per day (E = 75K)

**This machine today (Haiku-only delegation):**

| Task mix (haiku / sonnet / opus) | rate | 20/day | 40/day | 80/day |
|---|---:|---:|---:|---:|
| Balanced (⅓ / ⅓ / ⅓) | 26.7% | 400K | 800K | 1.60M |
| **Dev-realistic (50 / 35 / 15)** | **40.0%** | 600K | **1.20M** | 2.40M |
| Lookup-heavy (65 / 20 / 15) | 52.0% | 780K | 1.56M | 3.12M |
| Architecture-heavy (20 / 30 / 50) | 16.0% | 240K | 480K | 960K |

**Ceiling, both tiers delegating** (dev mix, 40/day): rate **54% → 1.62M/day**
(+420K/day vs Haiku-only). Lookup-heavy reaches **60%**.

Scaling is linear: double the prompts/day or double `E`, double the savings.

## Get your OWN number (Headroom-style, from real usage)

The hook logs one line per routing decision — **prompt text is never written,
only its length** — to `~/.claude/quota-router-log.jsonl`. After a few days:

```bash
python3 ~/.claude/hooks/quota-router/stats.py
```

```
quota-router  ·  E = 75K tokens/task  ·  haiku 1x / sonnet 3x / opus 5x

  day          prompts  haiku sonnet  opus   OTE saved
  2026-06-25        38     19      0    19        1.14M
  ...
  Opus-equivalent tokens saved:   <total>  (<pct>% of an all-Opus run)
  per day (avg):                  <per-day>
```

This counts savings **only on prompts actually delegated to a worker** — an
opus-tier prompt, or a sonnet prompt that fell through on `opus[1m]`, is logged
with `delegated=null` and books **zero**. So your real number reflects what the
router genuinely offloaded on your machine, never an ideal.

**Just one session** (each decision is tagged with its `session_id`):

```bash
python3 ~/.claude/hooks/quota-router/stats.py --last-session   # your current session
python3 ~/.claude/hooks/quota-router/stats.py --session <id>   # a specific one
```

`--last-session` picks the most recently logged session — i.e. the one you're in
right now — so you can finish a chunk of work and immediately see "this session
saved X tokens." (If you run several Claude Code windows at once, "most recent"
is whichever wrote last; use `--session <id>` to be exact.)

## Honesty caveats

- `E = 75K` is an estimate. Your real average could be 40K–150K; the savings scale
  linearly, so halve/double accordingly. Set it from your own data once you have a
  log.
- The cost model assumes equal token *volume* per task across tiers and ignores the
  small overhead of the Opus main loop relaying a worker's result. Both are minor
  relative to the 5×→1× tier gap.
- The mix is yours. A day of pure architecture work saves little (correctly — those
  prompts *should* stay on Opus). A day of lookups and small edits saves the most.
- These projections assume ideal routing; the benchmark measured 99.4% exact
  routing, which trims real savings by only ~0.2–0.4 percentage points. The
  independent third-vendor audit ([benchmark/CODEX_VERDICT.md](benchmark/CODEX_VERDICT.md))
  confirmed the savings math is "arithmetically honest, operationally optimistic."
