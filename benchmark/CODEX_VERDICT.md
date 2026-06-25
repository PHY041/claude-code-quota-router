# VERDICT

**SOUND-WITH-CAVEATS** - The locked data supports the headline benchmark math and is not fatally circular, but the evidence is a small synthetic/LLM-labeled upper-bound experiment with some provenance gaps and wording overclaims.

## Recomputed Numbers

I recomputed these with fresh Python over the raw artifacts, without importing the repo scoring functions. Field mapping:

- `benchmark/data/dataset.jsonl`: scoring ground truth is `truth`; rows have `id`, `lang`, `source`, `prompt`, `truth`.
- `benchmark/data/annotation_full.jsonl`: raw annotator fields are `label_gpt` and `label_pro`; rows have no explicit model-name metadata.
- `benchmark/data/candidates.jsonl`: candidate prompt provenance is `source` (`gold:*` or `gpt54:*`); no ground-truth field.
- `benchmark/data/results.json`: committed router predictions are `systems_preds["judge-flash (OURS)"]`, aligned by dataset order; I did not trust the precomputed `results` summary.
- `benchmark/data/savings.json`: summary artifact only; I recomputed savings from the confusion matrix.

| Check | Claimed | Recomputed | Result |
|---|---:|---:|---|
| Dataset size | 180 | 180 | PASS |
| Language split | EN 89 / ZH 91 | EN 89 / ZH 91 | PASS |
| Truth distribution | haiku 60 / sonnet 57 / opus 63 | haiku 60 / sonnet 57 / opus 63 | PASS |
| Annotator agreement | all items agree; kappa = 1.000 | 180/180 agree; observed agreement 100.0%; expected agreement 33.3889%; Cohen kappa = 1.000 | PASS |
| Dataset truth follows raw annotations | kept only both-agree labels | 0 mismatches; every `truth` equals `label_gpt == label_pro` | PASS |
| Disagreement handling | disagreements dropped | no disagreements exist in this artifact, so dropping is not exercised | PASS for artifact, untested path |
| Judge exact match | 99.4% | 179/180 = 99.4444% | PASS |
| Judge under-route rate | 0.0% | 0/180 = 0.0% | PASS |
| Judge over-route rate | 0.6% | 1/180 = 0.5556% | PASS |
| By-language exact | README headline says "identical accuracy"; detailed README says EN 89/89, ZH 90/91 | EN 89/89 = 100.0%; ZH 90/91 = 98.9011%; under-routes 0 in both | FAIL for "identical accuracy"; PASS for detailed counts |
| Effective benchmark savings | 39.1% | cost 548 vs all-Opus 900 = 39.1111% | PASS |
| Balanced mix savings | 39.8% | equal 1/3 mix cost/task 3.0111 vs 5 = 39.7778% | PASS |
| Dev mix savings | 53.7% | 50/35/15 mix cost/task 2.3167 vs 5 = 53.6667% | PASS |
| Gold-36 slice | 36/36, 0 under-routes | 36/36 exact, 0 under-routes | PASS |

Confusion matrix, rows = ground truth, columns = prediction:

| truth \ pred | haiku | sonnet | opus |
|---|---:|---:|---:|
| haiku | 59 | 1 | 0 |
| sonnet | 0 | 57 | 0 |
| opus | 0 | 0 | 63 |

The single non-exact item is `c077`, `lang=ZH`, `source=gpt54:haiku`: truth `haiku`, predicted `sonnet`. That is a safe over-route, not an under-route.

## Circularity Check

**Fatal circularity: NO.** I found no evidence that `gemini-2.5-flash` labels were used to construct `dataset.jsonl`.

Evidence:

- `annotation_full.jsonl` contains only `label_gpt` and `label_pro`; there is no `label_flash`, judge label, or `gemini-2.5-flash` field.
- `dataset.jsonl` has exactly the agreed label for every item: `truth == label_gpt == label_pro` for all 180 rows.
- `results.json` stores the judge predictions separately under `systems_preds["judge-flash (OURS)"]`. The one miss (`c077`) also proves the judge predictions were not simply copied from `truth`.
- Text search of the raw data files finds no literal `gemini-2.5-flash`, `gemini-2.5-pro`, or `gpt-5.4` model metadata. The exact model identities are therefore **not self-authenticating from the JSON artifacts alone**. They are supported by code and naming: `source=gpt54:*`, `benchmark/llm.py` defaulting OpenAI calls to `gpt-5.4`, `benchmark/annotate.py` calling `gemini-2.5-pro` for `label_pro`, `benchmark/run_benchmark.py` calling `gemini-2.5-flash`, and `hooks/judge.py` defaulting to `gemini-2.5-flash`.

Subtler bias: GPT-5.4 is both the candidate generator and annotator A. That is not fatal because annotators are called only with prompt text, and every label also had to match Gemini-2.5-Pro. But it is a real bias: GPT-5.4 generated 144/180 prompts and then one of the two ground-truth votes came from the same model family. This is disclosed in `benchmark/README.md`; it should be treated as a limitation, not hidden behind the headline.

Also, the judge shares the Google/Gemini family with annotator B (`gemini-2.5-pro`). OpenAI agreement blocks the worst circularity, but a shared Google-family prior is still possible.

## Savings Model

The savings arithmetic follows from the confusion matrix.

Actual benchmark mix:

- All-Opus baseline: `180 * 5 = 900`.
- Ground-truth optimal floor: `60*1 + 57*3 + 63*5 = 546`.
- Router cost: `59*1 + 1*3 + 57*3 + 63*5 = 548`.
- Effective savings: `(900 - 548) / 900 = 39.1111%`.
- Because there are zero under-routes, naive and effective savings are identical on this artifact.

Projected mixes:

- Per true-haiku expected cost is `(59*1 + 1*3) / 60 = 1.033333`; true-sonnet is `3.0`; true-opus is `5.0`.
- Equal balanced mix: `(1.033333 + 3 + 5) / 3 = 3.011111`, savings `39.7778%` -> 39.8%.
- Dev 50/35/15 mix: `0.50*1.033333 + 0.35*3 + 0.15*5 = 2.316667`, savings `53.6667%` -> 53.7%.
- Very lookup-heavy 60/30/10: savings `59.6%`.
- Architecture-heavy 20/30/50: savings `27.8667%` -> 27.9%.

Verdict on savings: **arithmetically honest, operationally optimistic**.

It does not count phantom savings for non-delegated tiers: `stats.py` books savings only when `delegated` is `haiku` or `sonnet`, and `hooks/judge.py` logs `delegated=None` for Opus or excluded tiers. The effective benchmark cost also charges redo cost for under-routes, though this router has none in the locked data.

But the savings are still a model, not measured production quota savings. They assume roughly equal task token volume across tiers, ignore the classifier API cost/latency, ignore Opus coordination/relay overhead, and do not measure redo cost from cheap-model execution failures. The 180-prompt benchmark validates routing labels, not end-to-end task completion, except for the separate 3-task Haiku case study.

## Overclaims Found

- README says "Works in English and Chinese with identical accuracy." Exact-match accuracy is not identical: EN is 89/89 = 100.0%, ZH is 90/91 = 98.9%. Under-route rate is identical at zero; exact accuracy is not.
- `benchmark/README.md` says "If we let any Gemini model also decide the ground-truth labels" that would be useless, then uses Gemini-2.5-Pro as annotator B. The OpenAI agreement mitigates this, and the later caveat admits Google overlap, but the "three different model families" framing is overstated: system under test and annotator B are both Google/Gemini.
- The raw JSON artifacts do not embed exact model names or per-call metadata. The model-identity claim depends on scripts and source naming, not on immutable raw records. A stronger benchmark artifact would write `annotator_model` and `judge_model` into the data.
- The headline "cheapest Claude model that can actually do it" is stronger than the validation. The benchmark proves agreement with LLM-derived difficulty labels, not that Haiku/Sonnet actually complete all delegated tasks correctly.
- Some repo wording around the gold-36 slice implies "hand-labeled/no LLM annotation" in the savings script. In the committed benchmark, `dataset.truth` for gold rows still equals the dual LLM annotations. The gold prompts are hand-written/hand-curated, but the committed truth labels are not independently human-adjudicated unless one treats the source categories as labels.

## Real Weaknesses

- Ground truth is LLM-generated, not a human gold set. Two LLMs can agree and still be jointly wrong.
- Perfect kappa is a warning sign as much as a strength. It suggests the prompts are highly separable, probably easier than messy real traffic.
- 144/180 prompts are synthetic GPT-5.4-generated and tier-targeted. Real Claude Code prompts include ambiguity, follow-ups, missing context, user shorthand, and repo-specific traps.
- GPT-5.4 is both generator and annotator A. The annotator was not given the `source` field, but the generated distribution may still align with GPT-5.4's own tier intuitions.
- Gemini-2.5-Pro annotator and Gemini-2.5-Flash judge share a vendor/model family. Not fatal, but not fully independent.
- N=180 is small. Observing 0 under-routes does not prove the true under-route rate is 0; a rough rule-of-three 95% upper bound is about 1.7%.
- The committed predictions are an ordered list, not per-item records with `id`, model, timestamp, raw response, or reason. The audit must assume array order matches `dataset.jsonl`.
- No live rerun or reproducibility seed is present. Regeneration is expected to drift.
- The benchmark measures prompt-level routing classification, not actual delegated task quality. The separate Haiku execution check is only 3 tasks.
- The cost model assumes equal token volume per task across model tiers and ignores Opus relay overhead, external judge latency, API failures, and main-loop override behavior.
- Only English and Chinese are covered. No evidence for other languages.

## Bottom Line

I would publish the locked-data result as **a real benchmark with caveats**: 99.4% exact, 0/180 under-routes, and 39.1% benchmark savings are correctly recomputed from the raw artifacts, and I do not see fatal Flash-in-ground-truth circularity.

I would not publish it as proof of production 99.4%/0% behavior or guaranteed 54% real savings. The honest claim is narrower: on a small, mostly synthetic, dual-LLM-labeled bilingual prompt set, `gemini-2.5-flash` matches the agreed tier almost perfectly and only makes one safe over-route.
