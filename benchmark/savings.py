#!/usr/bin/env python3
"""Quota-savings analysis + credibility slices.

(1) Uses OUR measured routing behavior (confusion matrix from results.json) to
    project savings under several realistic task-mixes -- because a balanced
    dataset understates savings for lookup-heavy real dev sessions.
(2) Reports the judge's accuracy on the HAND-LABELED gold-36 slice only
    (zero LLM annotation involved -> the most independent check we have).
(3) Shows the single non-exact route for full transparency.

Cost model: haiku=1x sonnet=3x opus=5x (Anthropic mid-2026 per-token relative;
all three tiers hold a 5:1 output:input price ratio, so relative per-token cost
is mix-independent). Orthogonal multipliers (batch -50%, prompt-cache up to
-90% cached input) apply equally to every system and are omitted here.
"""
import json
import pathlib

HERE = pathlib.Path(__file__).parent
RES = json.loads((HERE / "data" / "results.json").read_text())
FULL = [json.loads(l) for l in (HERE / "data" / "annotation_full.jsonl").read_text().splitlines() if l.strip()]
DATA = [json.loads(l) for l in (HERE / "data" / "dataset.jsonl").read_text().splitlines() if l.strip()]
COST = {"haiku": 1, "sonnet": 3, "opus": 5}
RANK = {"haiku": 0, "sonnet": 1, "opus": 2}

conf = RES["results"]["judge-flash (OURS)"]["confusion"]


def eff_cost_given_truth(t):
    """Expected effective cost for a task whose true tier is t, under our routing."""
    row = conf[t]
    n = sum(row.values())
    c = 0.0
    for p, cnt in row.items():
        c += cnt * (COST[p] + (COST[t] if RANK[p] < RANK[t] else 0))
    return c / n


per = {t: eff_cost_given_truth(t) for t in ("haiku", "sonnet", "opus")}

MIXES = {
    "benchmark (balanced 33/32/35)": (1 / 3, 1 / 3, 1 / 3),
    "dev-realistic (lookup-heavy 50/35/15)": (0.50, 0.35, 0.15),
    "very-lookup-heavy (60/30/10)": (0.60, 0.30, 0.10),
    "architecture-heavy (20/30/50)": (0.20, 0.30, 0.50),
}

print("Per-tier expected effective cost under OUR routing (opus=5 baseline/task):")
for t in ("haiku", "sonnet", "opus"):
    print(f"  truth={t:7} -> {per[t]:.3f}x")

print(f"\n{'task mix':40s} {'our cost/task':>14} {'opus cost/task':>15} {'savings':>9}")
print("-" * 82)
savings_out = {}
for name, (h, s, o) in MIXES.items():
    our = h * per["haiku"] + s * per["sonnet"] + o * per["opus"]
    sav = (5 - our) / 5 * 100
    savings_out[name] = round(sav, 1)
    print(f"{name:40s} {our:>14.3f} {5:>15} {sav:>8.1f}%")

# ---- gold-36 slice (hand-labeled only) ----
gold_ids = {r["id"] for r in DATA if r["source"].startswith("gold")}
preds = RES["systems_preds"]["judge-flash (OURS)"]
truth_by_id = {r["id"]: r["truth"] for r in DATA}
gold = [(r["id"], truth_by_id[r["id"]], p)
        for r, p in zip(DATA, preds) if r["id"] in gold_ids]
gex = sum(1 for _, t, p in gold if t == p)
gviol = sum(1 for _, t, p in gold if RANK[p] < RANK[t])
print(f"\nHAND-LABELED gold-36 slice (no LLM annotation): "
      f"exact {gex}/{len(gold)} = {gex/len(gold)*100:.1f}%, violations {gviol}")

# ---- transparency: every non-exact route ----
nonexact = [(r["id"], r["lang"], truth_by_id[r["id"]], p, r["prompt"])
            for r, p in zip(DATA, preds) if truth_by_id[r["id"]] != p]
print(f"\nNon-exact routes ({len(nonexact)}):")
for _id, lang, t, p, prompt in nonexact:
    kind = "VIOLATION" if RANK[p] < RANK[t] else "safe-overshoot"
    print(f"  [{lang}] {kind}: truth={t} pred={p} | {prompt[:60]}")

out = {"per_tier_effective_cost": per, "savings_by_mix": savings_out,
       "gold36": {"exact": gex, "n": len(gold), "violations": gviol},
       "non_exact": [{"id": i, "lang": l, "truth": t, "pred": p, "prompt": pr}
                     for i, l, t, p, pr in nonexact]}
(HERE / "data" / "savings.json").write_text(json.dumps(out, ensure_ascii=False, indent=2))
print("\nwrote savings.json")
