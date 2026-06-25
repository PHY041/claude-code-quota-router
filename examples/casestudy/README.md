# Case study: does the cheap tier actually do the work?

The benchmark proves the **router sends prompts to the right tier**. It does
*not* prove the cheap tier can actually *do* the work it's handed. This case
study closes that gap: three real `haiku`-tier tasks, executed end-to-end by a
genuine Haiku-pinned subagent against the sample service in `svc/`, graded by
hand against planted ground truth.

If the cheap model had fumbled any of these, the whole premise ("route lookups
to Haiku to save Opus quota") would be unsafe. It didn't.

## The sample service (`svc/`)

A tiny service with **deliberately planted, verifiable facts** so each task has
an objective right answer:

- `config.py` — reads **7** environment variables. Two are **required** (no
  default): `SVC_DATABASE_URL`, `SVC_JWT_SECRET`. Five have defaults
  (`SVC_REDIS_URL`, `SVC_MAX_RETRIES`=3, `SVC_REQUEST_TIMEOUT_S`=8.0,
  `SVC_LOG_LEVEL`=INFO, `SVC_FEATURE_NEW_BILLING`=false).
- `retry.py` — `fetch_with_retry()` retries `MAX_RETRIES` times with exponential
  backoff `time.sleep(2 ** attempt)` (1s, 2s, 4s), catching `TimeoutError`;
  `MAX_RETRIES` is imported from `config.py`.

## The three tasks (all `haiku` tier) and what Haiku returned

| # | Task | Ground truth | Haiku result | Verdict |
|---|------|--------------|--------------|---------|
| 1 | "List every env var this service reads." | 7 vars; 2 required, 5 with defaults | Listed all **7** with file + default for each; correctly flagged `SVC_DATABASE_URL` and `SVC_JWT_SECRET` as required (no default) | ✅ correct |
| 2 | "Where is the retry logic and how does the backoff work?" | `fetch_with_retry` in `retry.py`, 3 retries, exp backoff 1/2/4s, `TimeoutError` | Located `fetch_with_retry` in `retry.py`; explained `2 ** attempt` → 1/2/4s; named `TimeoutError`; **traced `MAX_RETRIES` back to `config.py`** | ✅ correct |
| 3 | "Add a docstring to `parse_config` (don't change behavior)." | Add docstring; body unchanged | Added an accurate docstring; function body byte-for-byte preserved | ✅ correct |

**3/3 correct.** Each task completed in roughly 6–18s and consumed ~74–75K
tokens *on the Haiku subagent* — i.e. those tokens never touched the Opus main
loop. Task 2 is the most reassuring: Haiku didn't just pattern-match the keyword
"retry", it followed the import across files to source the retry count.

## Why this is the right tier

These are pure lookup / mechanical-edit tasks — the exact profile the judge is
designed to send to Haiku, and the exact profile most people reach for Opus out
of habit. On the **per-token cost model (haiku 1× / sonnet 3× / opus 5×)**, doing
this work on Haiku instead of Opus is a **5× cheaper** unit cost for an identical
outcome:

| Tier | Relative per-token cost | Outcome on these 3 tasks |
|------|------------------------|--------------------------|
| Opus (habit) | 5× | correct |
| **Haiku (routed)** | **1×** | **correct** |

The router's safety rule means a task only lands on Haiku when the external
judge is confident it's pure lookup/mechanical — and even then the injected
directive lets Opus take over if it disagrees on inspection. So the downside of
a misroute is "Opus redoes it" (you pay the 3rd column of the benchmark's
`effective_cost`), not "you get a wrong answer." Across the 180-item benchmark
that misroute rate was **0**.

> Token/latency figures above are from one measured run on this machine and will
> vary with prompt, repo size, and model version. The point is not the exact
> token count — it's that the cheap tier produced the *correct* result on work
> that habitually goes to Opus.
