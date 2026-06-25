# Routing-fidelity benchmark

This directory contains everything needed to reproduce the numbers in the
top-level README from scratch. The design goal is a benchmark that is **not
circular** — the model being tested does not get to define what "correct"
means.

## The circularity problem (and how we avoid it)

The router's judge is `gemini-2.5-flash`. If that same model also decided the
ground-truth labels, the benchmark would just measure "does Flash agree with
itself" — useless. So the model under test **never labels its own exam**: ground
truth comes from two *other* annotators, and the key independence guard is that
one of them is a **different vendor** (OpenAI). Two vendors fill three separate
roles below. (Honest caveat: annotator B, `gemini-2.5-pro`, shares Google's
family with the judge — so it's the **OpenAI** annotator's independent agreement
that actually rules out same-model circularity, not a clean three-family split.)

| Role | Model | Family | Used for |
|------|-------|--------|----------|
| Candidate generator | GPT-5.4 | OpenAI | writing realistic prompts (`gen_candidates.py`) |
| Annotator A | GPT-5.4 | OpenAI | ground-truth label (`annotate.py`) |
| Annotator B | Gemini-2.5-Pro | Google | ground-truth label (`annotate.py`) |
| **System under test** | **Gemini-2.5-Flash** | **Google** | **the router's judge** (`run_benchmark.py`) |

Ground truth = **only the items where annotator A and annotator B independently
agree.** Disagreements are dropped (and logged), so the judge is never graded
against a contested label.

Annotators are told to label the **intrinsic minimum tier** needed to do the
task correctly, with *no* safety margin. The router's "when in doubt, escalate"
bias is deliberately **not** baked into the ground truth — otherwise we'd be
rewarding the judge for being paranoid. That bias instead shows up later, and
honestly, as `overshoot` (routing up = safe but slightly more expensive).

## Dataset

180 ground-truth prompts (`data/dataset.jsonl`), bilingual:

- **EN: 89 · ZH: 91**
- truth distribution **haiku 60 · sonnet 57 · opus 63**
- **36** are hand-curated "gold" prompts (`source: gold:*`), including the
  short-but-deep traps that are the hardest routing case
  (*"Is this function thread-safe?"*, *"这个分布式锁的实现有没有问题"*). The other
  144 are GPT-5.4-generated across 3 tiers × 2 languages.

## Metrics

Tiers are ranked `haiku(0) < sonnet(1) < opus(2)`. For each prediction vs truth:

- **exact** — `pred == truth` (optimal route)
- **violation** — `rank(pred) < rank(truth)`: a hard task sent to a too-weak
  model. **This is the only metric that represents a quality failure.** It must
  be ~0.
- **overshoot** — `rank(pred) > rank(truth)`: routed *up*. Safe; costs a little
  more than optimal. The price of the safety bias.
- **savings_capture** — `pred == truth AND truth != opus`: correctly downshifted
  a task off Opus.

### Cost model

Relative per-token cost, Anthropic mid-2026: **haiku 1× · sonnet 3× · opus 5×**.
All three tiers hold the same 5:1 output:input price ratio, so the relative
per-token figure is mix-independent. Orthogonal discounts (batch −50%,
prompt-cache up to −90% on cached input) apply equally to *every* system
compared here, so they are omitted.

Two cost numbers, and the difference matters:

- **naive_cost** = `Σ cost(pred)` — optimistic; assumes every cheap route
  *worked*.
- **effective_cost** = `Σ cost(pred) + cost(truth) when pred under-routed` — a
  failed cheap route has to be redone on the correct tier, so you pay twice and
  you do **not** get to keep the "savings" you booked by under-routing. This is
  the number that actually reflects quality failures. A router with great naive
  savings but many violations gets punished here.

Baselines: **all-opus = 180 × 5 = 900** (status quo); **ground-truth-optimal
floor = Σ cost(truth) = 546**.

## Reproduce

```bash
export OPENAI_API_KEY="..."          # generator + annotator A
export GOOGLE_GENAI_API_KEY="..."    # annotator B + system under test

cd benchmark
python3 llm.py                 # smoke-test all three model families
python3 gen_candidates.py      # -> data/candidates.jsonl   (uses GPT-5.4)
python3 annotate.py            # -> data/dataset.jsonl + annotation_full.jsonl
python3 run_benchmark.py       # -> data/results.json       (runs the live judge)
python3 savings.py             # -> data/savings.json       (mix projections)
```

`run_benchmark.py` imports the **exact deployed hook** from `../hooks/judge.py`
(`SYS` prompt and `SCHEMA` verbatim), so the benchmark grades the same classifier
you actually run — not a reimplementation.

The committed `data/*.jsonl` / `data/*.json` are the locked artifacts behind the
README. Regenerating with live models will produce *slightly* different
generated prompts (temperature 0.95 generation), so exact counts can drift by a
few items; the hand-labeled gold-36 slice is deterministic and is the most
stable check.

## Honest caveats

- **Cohen's κ = 1.000.** On this set the two annotator families agreed on every
  item. That is partly a feature (clean ground truth) and partly a warning:
  GPT-generated, tier-targeted prompts are *more separable* than messy
  real-world prompts. Real traffic will be harder than this benchmark, so treat
  the headline accuracy as an **upper bound**, not a field estimate. The gold-36
  hand-written slice — including the deliberately nasty short-deep traps — is the
  closest thing here to adversarial input.
- **The judge shares a vendor with annotator B** (both Google). Annotator A
  (OpenAI) is the independent cross-check; agreement between A and B before the
  judge ever runs is what makes the label trustworthy, but a Google-family
  prior cannot be fully ruled out. A future pass with a third-vendor annotator
  (e.g. an open-weights labeler) would tighten this.
- Balanced-dataset savings **understate** real savings for lookup-heavy dev
  sessions; `savings.py` projects several task-mixes precisely because the 33/33/33
  benchmark mix is not how people actually use a coding agent.
