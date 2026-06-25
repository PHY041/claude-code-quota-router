# claude-code-quota-router

Route each Claude Code prompt to the **cheapest Claude model that can actually
do it** — and keep your Opus quota for the hard stuff.

A tiny, fast, **external** model (default `gemini-2.5-flash`) grades every prompt
into `haiku` / `sonnet` / `opus`. Lookups and mechanical edits get delegated to a
Haiku or Sonnet subagent; genuinely hard prompts stay on Opus. The classifier
runs off a third-party API, so **grading costs ≈ $0 and burns zero Claude
subscription quota**.

It only ever routes **down**, never silently sends a hard task to a weak model
(measured under-route rate on a 180-prompt benchmark: **0**), and **fails open** —
any error, timeout, or missing key just lets Opus handle the prompt as usual.

Works in both **English and Chinese** — **0 under-routes in each language** on
the benchmark (exact-match 100% EN / 98.9% ZH; the one miss is a safe over-route).

> Scope: this is built for **Claude Code on a Max/Pro subscription**, where the
> three native tiers (Opus 4.8 / Sonnet 4.6 / Haiku 4.5) are all covered and the
> goal is stretching your quota — *not* a per-token API cost optimizer and *not*
> a multi-vendor proxy. The work is always done by a native Claude model; only
> the difficulty *grading* is outsourced.

---

## Why

People reach for Opus 4.8 out of habit — even to ask *"which file defines the
auth middleware?"*. That answer doesn't need a frontier model; it needs `grep`.
On a Max plan every one of those reflexive Opus calls eats quota you'd rather
spend on architecture and debugging. This router fixes the reflex without you
having to think about it, and without risking a wrong answer on the hard stuff.

## How it works

```
you type a prompt
      │
      ▼
UserPromptSubmit hook ──► gemini-2.5-flash judge (external, ~$0, 0 Claude quota)
      │                         │
      │              tier = haiku / sonnet / opus
      │                         │
      ├── opus ────────────────► (inject nothing) Opus main loop handles it
      │
      └── haiku / sonnet ──────► inject a directive telling the Opus main loop to
                                  spawn a model-pinned subagent (worker-haiku /
                                  worker-sonnet), let it do the work, and relay
                                  the result. The work-tokens burn on the cheap
                                  model; your Opus quota is preserved.
```

Mechanism: the hook prints a single `hookSpecificOutput.additionalContext`
string (the [documented UserPromptSubmit contract](https://docs.claude.com/en/docs/claude-code/hooks)).
Your session model never changes — it stays Opus, and Opus *delegates*. The
injected directive also explicitly tells Opus it may **override and take over**
if, on inspection, the task was under-graded. So the judge is an optimization,
not an authority: the floor is always Opus.

**Quality-first by design.** The judge's rulebook is "when in doubt, escalate"
(`haiku < sonnet < opus`), and short-but-deep traps (*"is this thread-safe?"*,
*"会不会死锁"*) are forced to `opus` regardless of length. The cost of that bias is
occasional harmless over-routing; the benefit is a measured **0% under-route
rate**.

## Install

Requires Python 3 (standard library only — no pip installs) and a Google AI
Studio key for the judge.

```bash
git clone https://github.com/<you>/claude-code-quota-router
cd claude-code-quota-router
./install.sh
export GOOGLE_GENAI_API_KEY="..."   # https://aistudio.google.com/apikey — put it in your shell profile
```

`install.sh` copies the hook, the two worker agents, and an example config into
`~/.claude`, and registers the `UserPromptSubmit` hook in `~/.claude/settings.json`
(idempotent, with a timestamped backup). Restart Claude Code afterwards.

Sanity-check the judge in isolation:

```bash
echo '{"prompt":"where is the auth middleware defined"}' | python3 ~/.claude/hooks/quota-router/judge.py
# → JSON routing to worker-haiku
echo '{"prompt":"redesign the auth architecture for multi-tenant SaaS, with tradeoffs"}' | python3 ~/.claude/hooks/quota-router/judge.py
# → (no output: Opus handles it directly)
```

### ⚠️ If your main loop runs at 1M context (`opus[1m]`) — read this

A model-pinned subagent **inherits the parent session's `[1m]` flag**. Haiku has
no 1M tier, so the flag is harmlessly dropped and **haiku delegation works**.
But `sonnet[1m]` is a *separate paid SKU*, so a Sonnet-pinned subagent launched
from an `opus[1m]` session **fails instantly** (upstream Claude Code bug
[#57249](https://github.com/anthropics/claude-code/issues/57249), open at time
of writing). Set `delegate_tiers` accordingly:

| Your main-loop model | `delegate_tiers` | Result |
|----------------------|------------------|--------|
| Opus, standard context | `["haiku","sonnet"]` *(default)* | both workers run |
| **Opus 1M (`opus[1m]`)** | **`["haiku"]`** | haiku delegated; sonnet-tier prompts fall through to Opus (still correct, just not downshifted) |

Edit `~/.claude/model-router.json` to change it. When `sonnet` is dropped,
sonnet-tier prompts are simply handled by Opus — no failure, just less savings.

## Results

Reproducible benchmark (`benchmark/`), **180 hand- and model-labeled prompts**,
bilingual (EN 89 / ZH 91), ground truth fixed by **two independent annotators**
(OpenAI **GPT-5.4** + Google **Gemini-2.5-Pro**), kept **only where both agree** —
*neither is the `gemini-2.5-flash` model under test*. The cross-vendor guard is
GPT-5.4: Gemini-2.5-Pro shares Google's family with the judge, so it's OpenAI's
independent agreement that rules out same-model circularity (see *Independent
audit* below). Cost model: **haiku 1× · sonnet 3× · opus 5×** (relative
per-token, Anthropic mid-2026).

| System | Exact route | **Under-route (quality risk)** | Effective savings vs all-Opus |
|--------|:----------:|:------------------------------:|:-----------------------------:|
| all-Opus (status quo) | 35.0% | **0%** | 0% (baseline = 900) |
| English keyword router, default→sonnet | 57.8% | **23.3%** | 19.1% |
| English keyword router, default→opus | 57.8% | **5.6%** | 15.3% |
| Bilingual keyword router (steel-man), default→sonnet | 77.2% | **12.2%** | 30.2% |
| **This router (`gemini-2.5-flash` judge)** | **99.4%** | **0.0%** | **39.1%** |

Two things to read off that table:

1. **Naive keyword routers leak quality.** A plausible English keyword router
   under-routes **23%** of tasks — and on Chinese prompts that's **31 of 91**
   (it has no Chinese keywords, so everything falls to the default tier). Even
   the bilingual steel-man, hand-given Chinese keywords, still under-routes
   **12%**. Under-routing is the failure that matters: a hard task on a weak
   model is a wrong/!shallow answer, and you pay *again* to redo it on Opus.
2. **The LLM judge gets the savings *without* the leakage** — 39.1% effective
   savings at a **0%** under-route rate, vs Opus.

> **Why two cost numbers?** *Naive* savings assume every cheap route worked.
> *Effective* savings add the cost of redoing under-routed tasks on the correct
> tier — because you don't get to keep "savings" you won by sending a hard task
> to a weak model. The keyword routers' naive savings look fine (40%+); their
> *effective* savings collapse precisely because they under-route. This router's
> two numbers are identical (39.1% / 39.1%) because it never under-routes.

### Confusion matrix (this router)

Rows = ground truth, columns = where the judge sent it. Off-diagonal **below**
the diagonal = under-routes (quality risk); **above** = safe over-routes.

|  truth ＼ routed | → haiku | → sonnet | → opus |
|---|:---:|:---:|:---:|
| **haiku** (60) | 59 | 1 | 0 |
| **sonnet** (57) | 0 | 57 | 0 |
| **opus** (63) | 0 | 0 | 63 |

179/180 exact. The single miss is a **safe over-route** (a ZH lookup graded one
tier high — *"列一下 data pipeline 里所有读取 s3:// 开头路径的地方"*), never the
dangerous direction. **0 under-routes. 0 opus tasks downgraded.** By language:
EN 89/89, ZH 90/91, zero under-routes in either.

### Savings scale with how you actually work

The benchmark mix is balanced (≈⅓ each tier). Real coding sessions are
lookup-heavy, which is exactly where this saves most. Projected from the
measured confusion matrix (`benchmark/savings.py`):

| Task mix | Effective savings vs all-Opus |
|----------|:-----------------------------:|
| Balanced (⅓ / ⅓ / ⅓) | 39.8% |
| **Dev-realistic (lookup-heavy 50 / 35 / 15)** | **53.7%** |
| Very lookup-heavy (60 / 30 / 10) | 59.6% |
| Architecture-heavy (20 / 30 / 50) | 27.9% |

### Independent audit

The benchmark was re-audited by an **independent model from a third vendor**
(OpenAI's Codex CLI) under a deliberately skeptical brief: trust only the raw
data files, recompute every headline number with fresh code, and hunt for
circularity or overclaiming. Verdict: **SOUND-WITH-CAVEATS**.

- Every headline number reproduced exactly from the raw artifacts — 179/180
  exact (99.4%), **0/180 under-routes**, 39.1% effective savings, κ = 1.000.
- **No fatal circularity**: `gemini-2.5-flash` labels appear nowhere in the
  ground truth, and the single miss (`c077`) proves predictions weren't copied
  from the truth labels.
- Caveats it raised (now reflected above): ground truth is LLM-labeled, not
  human-adjudicated; 144/180 prompts are synthetic; N=180 is small (0
  under-routes implies only a ~1.7% rule-of-three upper bound, not a proven 0%);
  annotator B (`gemini-2.5-pro`) shares Google's family with the judge; and the
  benchmark measures routing *classification*, not delegated-task completion.

Full report, including the recomputation tables: [`benchmark/CODEX_VERDICT.md`](benchmark/CODEX_VERDICT.md).

### Track your own savings (Headroom-style)

> Full per-day token math, the OTE formula, and a sensitivity table:
> **[SAVINGS.md](SAVINGS.md)**. TL;DR — a typical 40-prompt dev day on `opus[1m]`
> saves **≈1.2M Opus-equivalent tokens/day** (≈36M/month); **1.62M/day** once
> Sonnet delegation is unblocked.


The hook logs one line per routing decision (again: **prompt text is never
written**, only its length), and `stats.py` turns that log into a running tally
of how much Opus quota you've actually saved:

```bash
python3 ~/.claude/hooks/quota-router/stats.py
```

```
quota-router  ·  E = 75K tokens/task  ·  haiku 1x / sonnet 3x / opus 5x

  day          prompts  haiku sonnet  opus   OTE saved
  2026-06-25        37     22      9     6        1.59M
  ----------------------------------------------------
  total             37     22      9     6        1.59M

  Opus-equivalent tokens saved:   1.59M  (57% of an all-Opus run of these 37 prompts)
  context offloaded from Opus main loop: ~2.32M (31 prompts ran on a worker)
```

**The metric.** A given task costs roughly the same number of tokens `E` on any
model (same files read, same tool calls) — `E` defaults to **75K**, the measured
case-study figure. On the `haiku 1× / sonnet 3× / opus 5×` cost model, routing a
task *down* instead of to Opus saves, in **Opus-equivalent tokens (OTE)**:
`haiku → 0.8·E`, `sonnet → 0.4·E`, `opus → 0`. Savings are booked **only on
prompts actually delegated**, so under `opus[1m]` (haiku-only delegation) the
sonnet-graded prompts count as exactly zero — no phantom savings.

**Get a number before you've logged anything** by projecting from a task mix:

```bash
python3 ~/.claude/hooks/quota-router/stats.py --project --per-day 40 --mix dev
# 40 prompts/day, dev-realistic mix → ~1.6M OTE/day  ≈  48M OTE/month saved
```

The projection's rate (`0.8·h + 0.4·s`) reproduces the benchmark's by-mix
numbers from first principles (balanced → 40% ≈ measured 39.8%; dev-realistic →
54% ≈ measured 53.7%), so the daily figure is grounded in the same experiment,
not a separate hand-wave. Tune `E` to your own usage with `--tokens` or
`est_tokens_per_task` in the config.

### Does the cheap tier actually do the work?

Routing correctly is worthless if Haiku then fumbles the task. Separately
verified in [`examples/casestudy/`](examples/casestudy/README.md): **3 real
haiku-tier tasks** (list env vars / trace retry-backoff logic / add a docstring),
executed by a genuine Haiku-pinned subagent against a sample service with planted
ground truth — **3/3 correct**, at 1× the per-token cost of doing them on Opus.

## Configuration

`~/.claude/model-router.json` (see `config/model-router.example.json`):

| Key | Default | Meaning |
|-----|---------|---------|
| `enabled` | `true` | master switch |
| `judge_provider` | `"google"` | `"google"` (Gemini) or `"openai-compatible"` (any `/chat/completions` endpoint) |
| `judge_model` | `"gemini-2.5-flash"` | the grading model |
| `judge_api_key_env` | `"GOOGLE_GENAI_API_KEY"` | env var that holds the judge key (never the key itself) |
| `judge_base_url` | `""` | override endpoint; needed for self-hosted / proxied OpenAI-compatible judges |
| `tier_agent` | `{"haiku":"worker-haiku","sonnet":"worker-sonnet"}` | subagent per tier |
| `delegate_tiers` | `["haiku","sonnet"]` | which tiers get delegated (set to `["haiku"]` on `opus[1m]` — see above) |
| `timeout` | `4` | judge timeout in seconds; on timeout, fail open to Opus |
| `min_chars` | `0` | skip prompts shorter than this |
| `log_enabled` | `true` | append one JSONL line per routing decision so `stats.py` can tally savings (the prompt **text is never written** — only its char count) |
| `log_path` | `""` | decision log file; `""` → `~/.claude/quota-router-log.jsonl` |
| `est_tokens_per_task` | `75000` | avg tokens a task burns on its worker model; used **only** by `stats.py` to convert decisions into Opus-equivalent tokens saved |

**Bypass any single prompt** by starting it with `~` (the hook skips `/`, `<`,
and `~` prefixes). **Disable entirely** by setting `enabled: false` or removing
the hook from `settings.json`.

### Using a different judge

The judge just needs to be cheap, fast, and decent at classification. To use an
OpenAI-compatible endpoint instead of Gemini:

```json
{
  "judge_provider": "openai-compatible",
  "judge_model": "gpt-5.4-mini",
  "judge_api_key_env": "OPENAI_API_KEY",
  "judge_base_url": "https://api.openai.com/v1"
}
```

Any OpenAI-style `/chat/completions` server works (self-hosted, a proxy, a
cheaper vendor) — point `judge_base_url` at it and put the key in the env var
named by `judge_api_key_env`.

## Honest limitations

- **The accuracy is an upper bound, not a field estimate.** The two annotators
  agreed on every item (Cohen's κ = 1.000), which means the ground truth is
  clean *but also* that GPT-generated, tier-targeted prompts are more separable
  than messy real prompts. Your real traffic will be harder than this benchmark.
  The hand-written gold-36 slice (incl. the short-deep traps) is the closest
  thing here to adversarial input, and the judge scored **36/36, 0 under-routes**
  on it — but that's still 36 prompts, not your repo.
- **The judge shares a vendor (Google) with one of the two annotators.** GPT-5.4
  is the independent cross-check, and a label only counts when both families
  agree *before* the judge runs — but a Google-family prior can't be fully ruled
  out. A third-vendor annotator would tighten this.
- **`opus[1m]` can't delegate the sonnet tier** (upstream bug #57249) — handled
  by `delegate_tiers`, but it means 1M users capture less of the sonnet-tier
  savings until that bug is fixed.
- **It adds one external API round-trip per prompt** (~0.5–2s, capped by
  `timeout`). Fail-open means a slow/down judge costs you nothing but that
  timeout; it never blocks you.
- **Savings are relative**, in the cost model's per-token units, not dollars —
  on a flat-rate Max plan the real win is *more work per quota window*, which is
  what most users actually hit.

This is **not** claimed to be the best router in existence — it's a transparent,
reproducible one with the benchmark and the warts in the open. Re-run everything
yourself: see [`benchmark/README.md`](benchmark/README.md).

## Repo layout

```
hooks/judge.py                    the UserPromptSubmit judge hook (the whole router)
agents/worker-haiku.md            Haiku-pinned execution subagent
agents/worker-sonnet.md           Sonnet-pinned execution subagent
config/model-router.example.json  example config
config/settings.snippet.json      the hook registration to merge into settings.json
benchmark/                        reproducible 3-system benchmark + locked data
examples/casestudy/               live proof the cheap tier does the work
install.sh                        one-shot installer
```

## License

MIT © 2026 Haoyang Pang
