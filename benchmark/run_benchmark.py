#!/usr/bin/env python3
"""Routing-fidelity benchmark: 3 systems vs the dual-annotated ground truth.

Systems
  1. all-opus            -- the status quo (everything on the strongest model)
  2. keyword-en          -- naive English keyword/regex router (what most
                            off-the-shelf cost routers do)
  3. keyword-bilingual   -- a GOOD-FAITH keyword router with hand-added Chinese
                            keywords (steel-man, not straw-man)
  4. judge-flash         -- OUR system: the EXACT deployed gemini-2.5-flash
                            classifier (SYS imported verbatim from the live hook)

Metrics (rank haiku<sonnet<opus)
  exact            pred == truth                          (optimal route)
  violation        rank(pred) < rank(truth)               (UNDER-route = quality risk; must be ~0)
  overshoot        rank(pred) > rank(truth)               (over-route = safe, costs more)
  savings_capture  pred==truth AND truth!=opus            (correctly downshifted)

Cost model (Anthropic mid-2026, per-token relative): haiku=1x sonnet=3x opus=5x.
  naive_cost      sum cost(pred)                          -- optimistic, assumes every route works
  effective_cost  sum cost(pred) + cost(truth) if violation  -- a failed cheap route must be redone
                                                             on the correct tier; you don't get to
                                                             keep "savings" you won by under-routing
Baselines: all-opus = N*5 ; ground-truth-optimal floor = sum cost(truth).
"""
import json
import pathlib
import re
import concurrent.futures as cf
import sys as _sys

HERE = pathlib.Path(__file__).parent
_sys.path.insert(0, str(HERE.parent / "hooks"))
import judge as live          # the repo's own hook -> SYS, SCHEMA verbatim
from llm import gemini, loads_lenient

DATA = HERE / "data" / "dataset.jsonl"
OUT = HERE / "data" / "results.json"
RANK = {"haiku": 0, "sonnet": 1, "opus": 2}
COST = {"haiku": 1, "sonnet": 3, "opus": 5}


# --------------------------------------------------------------------------- #
# System 2/3: keyword routers
# --------------------------------------------------------------------------- #
# English keyword router (representative of naive cost routers). Checks the
# strongest signal first: opus -> haiku -> sonnet -> default.
KW_EN_OPUS = re.compile(r"\b(architect\w*|design|redesign|scalab\w*|distributed|concurren\w*|"
                        r"thread[- ]?safe|deadlock|race condition|memory leak|optimi[sz]e|"
                        r"performance|complexity|big[- ]?o|o\(n|security|audit|vulnerab\w*|"
                        r"tradeoff|trade-off|why is|debug|bottleneck)\b", re.I)
KW_EN_HAIKU = re.compile(r"\b(where|what does|what is|locate|list|show me|find the|which file|"
                         r"rename|format|prettier|git (commit|push|add|status)|grep)\b", re.I)
KW_EN_SONNET = re.compile(r"\b(fix|implement|add|write|create|refactor|test|endpoint|"
                          r"function|component|pagination|validation|bug)\b", re.I)

# Bilingual steel-man: same English + hand-tuned Chinese keywords.
KW_ZH_OPUS = re.compile(r"架构|设计|重新设计|分布式|并发|线程安全|死锁|竞态|内存泄漏|优化|性能|"
                        r"复杂度|安全|审计|漏洞|权衡|取舍|为什么|深度|瓶颈|可扩展")
KW_ZH_HAIKU = re.compile(r"在哪|哪个文件|是什么|干嘛|干什么|列(一下|出|表)|找一?下|重命名|格式化|"
                         r"提交|commit|push|有哪些")
KW_ZH_SONNET = re.compile(r"修复|修一?下|实现|加(一?个|上)|写(一?个)|新建|重构|测试|接口|分页|校验|函数|组件|bug")


def route_keyword(prompt: str, bilingual: bool) -> str:
    if KW_EN_OPUS.search(prompt):
        return "opus"
    if bilingual and KW_ZH_OPUS.search(prompt):
        return "opus"
    if KW_EN_HAIKU.search(prompt):
        return "haiku"
    if bilingual and KW_ZH_HAIKU.search(prompt):
        return "haiku"
    if KW_EN_SONNET.search(prompt):
        return "sonnet"
    if bilingual and KW_ZH_SONNET.search(prompt):
        return "sonnet"
    return "DEFAULT"   # resolved per-policy below


def keyword_system(rows, bilingual, default):
    preds = []
    for r in rows:
        p = route_keyword(r["prompt"], bilingual)
        preds.append(default if p == "DEFAULT" else p)
    return preds


# --------------------------------------------------------------------------- #
# System 4: our judge (deployed gemini-2.5-flash classifier, verbatim SYS)
# --------------------------------------------------------------------------- #
def judge_one(prompt):
    try:
        txt = gemini(live.SYS, prompt, model="gemini-2.5-flash",
                     schema=live.SCHEMA, temperature=0.0)
        t = loads_lenient(txt).get("tier")
        return t if t in RANK else "opus"   # unknown -> fail safe up
    except Exception:
        return "opus"                        # fail-open == Opus handles it


# --------------------------------------------------------------------------- #
# grading
# --------------------------------------------------------------------------- #
def grade(rows, preds):
    n = len(rows)
    exact = viol = over = save = 0
    naive = eff = 0
    conf = {t: {"haiku": 0, "sonnet": 0, "opus": 0} for t in ("haiku", "sonnet", "opus")}
    by_lang = {"EN": {"n": 0, "exact": 0, "viol": 0}, "ZH": {"n": 0, "exact": 0, "viol": 0}}
    viols = []
    for r, p in zip(rows, preds):
        t = r["truth"]
        conf[t][p] += 1
        naive += COST[p]
        eff += COST[p] + (COST[t] if RANK[p] < RANK[t] else 0)
        by_lang[r["lang"]]["n"] += 1
        if p == t:
            exact += 1
            by_lang[r["lang"]]["exact"] += 1
            if t != "opus":
                save += 1
        elif RANK[p] < RANK[t]:
            viol += 1
            by_lang[r["lang"]]["viol"] += 1
            viols.append({"lang": r["lang"], "pred": p, "truth": t, "prompt": r["prompt"]})
        else:
            over += 1
    base = n * COST["opus"]
    floor = sum(COST[r["truth"]] for r in rows)
    return {
        "n": n,
        "exact": exact, "exact_pct": round(exact / n * 100, 1),
        "violation": viol, "violation_pct": round(viol / n * 100, 1),
        "overshoot": over, "overshoot_pct": round(over / n * 100, 1),
        "savings_capture": save,
        "naive_cost": naive, "naive_savings_pct": round((base - naive) / base * 100, 1),
        "effective_cost": eff, "effective_savings_pct": round((base - eff) / base * 100, 1),
        "baseline_opus_cost": base, "optimal_floor_cost": floor,
        "confusion": conf, "by_lang": by_lang, "violations": viols,
    }


def main():
    rows = [json.loads(l) for l in DATA.read_text().splitlines() if l.strip()]
    print(f"benchmark on {len(rows)} ground-truth items "
          f"(EN={sum(1 for r in rows if r['lang']=='EN')}, "
          f"ZH={sum(1 for r in rows if r['lang']=='ZH')})\n")

    systems = {}
    systems["all-opus"] = ["opus"] * len(rows)
    systems["keyword-en(default=sonnet)"] = keyword_system(rows, False, "sonnet")
    systems["keyword-en(default=opus)"] = keyword_system(rows, False, "opus")
    systems["keyword-bilingual(default=sonnet)"] = keyword_system(rows, True, "sonnet")

    print("running deployed gemini-2.5-flash judge on all items...")
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        systems["judge-flash (OURS)"] = list(ex.map(judge_one, [r["prompt"] for r in rows]))

    results = {name: grade(rows, preds) for name, preds in systems.items()}
    OUT.write_text(json.dumps({"results": results,
                               "systems_preds": systems,
                               "cost_model": COST}, ensure_ascii=False, indent=2))

    # ------- print tables -------
    hdr = f"{'system':38s} {'exact%':>7} {'viol%':>6} {'over%':>6} {'eff.save%':>10} {'naive.save%':>11}"
    print("\n" + hdr)
    print("-" * len(hdr))
    for name, m in results.items():
        print(f"{name:38s} {m['exact_pct']:>7} {m['violation_pct']:>6} {m['overshoot_pct']:>6} "
              f"{m['effective_savings_pct']:>10} {m['naive_savings_pct']:>11}")

    print("\nEN / ZH split (exact%, viol count):")
    for name, m in results.items():
        en, zh = m["by_lang"]["EN"], m["by_lang"]["ZH"]
        print(f"  {name:38s} EN {en['exact']}/{en['n']} (v{en['viol']})  "
              f"ZH {zh['exact']}/{zh['n']} (v{zh['viol']})")

    j = results["judge-flash (OURS)"]
    print(f"\nOURS confusion (rows=truth, cols=pred):")
    print(f"  {'':8}{'haiku':>8}{'sonnet':>8}{'opus':>8}")
    for t in ("haiku", "sonnet", "opus"):
        c = j["confusion"][t]
        print(f"  {t:8}{c['haiku']:>8}{c['sonnet']:>8}{c['opus']:>8}")
    print(f"\n  baseline all-opus cost: {j['baseline_opus_cost']}  | "
          f"optimal floor: {j['optimal_floor_cost']}  | ours effective: {j['effective_cost']}")
    if j["violations"]:
        print(f"\n  OURS violations ({len(j['violations'])}):")
        for v in j["violations"]:
            print(f"    [{v['lang']}] {v['pred']}<{v['truth']}: {v['prompt'][:60]}")
    else:
        print("\n  OURS violations: 0  ✓ (no hard task was ever under-routed)")


if __name__ == "__main__":
    main()
