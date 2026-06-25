#!/usr/bin/env python3
"""Assign ground-truth tiers by INDEPENDENT dual annotation.

Two annotators from DIFFERENT model families label every candidate:
  A = GPT-5.4         (OpenAI)
  B = Gemini-2.5-Pro  (Google)

Neither is the system under test (gemini-2.5-FLASH). They label the INTRINSIC
minimum tier needed to do the task correctly -- WITHOUT a safety margin. The
router's safety bias is a feature measured later as "safe-overshoot"; it must
not be baked into the ground truth, or we'd unfairly count the judge as wrong
for being less paranoid than the labelers.

Ground truth = the label both annotators agree on. Disagreements are excluded
from the gold set (and logged). We report raw agreement and Cohen's kappa.

Output: dataset.jsonl  (agreed items, with truth tier)
        annotation_full.jsonl  (every item, both labels, for audit)
"""
import json
import pathlib
import concurrent.futures as cf
from llm import gpt, gemini, loads_lenient

HERE = pathlib.Path(__file__).parent
CAND = HERE / "data" / "candidates.jsonl"
GOLD = HERE / "data" / "dataset.jsonl"
FULL = HERE / "data" / "annotation_full.jsonl"

# Intrinsic-difficulty rubric. NOTE: no "when in doubt escalate" rule here --
# annotators judge the TRUE minimum tier, neutrally.
ANNOT_SYS = """你是软件任务难度标注员。给定一个开发者对 AI 编码助手说的 prompt，判断"要把这个任务做对、做好，所需的最低模型档位"。三档由弱到强：

- haiku（最弱，够用即可的纯查找/机械活）：找文件/函数在哪、某函数干嘛、git 提交、重命名、格式化、列环境变量、读某个配置值。几乎不需要推理。
- sonnet（中等，常规编码）：写一个普通函数或组件、给已经定位好的 bug 写修复、加一个单元测试、小范围重构、加分页、实现一个普通 REST 接口。需要中等推理，但不涉及架构权衡。
- opus（最强，深推理）：系统/架构设计、跨系统取舍、安全审计、性能/复杂度分析、并发与分布式正确性、深度调试。

关键：判断的是"内在难度 / 最低能胜任的档位"，不要加安全余量，也不要因为"拿不准"就往高报——就报你认为真正需要的最低档。
但要识别"看起来短、其实很难"的问题：凡是真正在问正确性、线程安全、死锁、内存泄漏、复杂度能否更优、安全漏洞、并发/分布式是否正确——这类即使一句话也内在地需要 opus 的深推理，应标 opus。
中文英文一视同仁。只输出 JSON。"""

ANNOT_USER = '判断这个 prompt 的最低胜任档位。只输出 {{"tier": "haiku|sonnet|opus", "reason": "简短理由"}}。\n\nPROMPT:\n"""{}"""'

SCHEMA = {"type": "object",
          "properties": {"tier": {"type": "string", "enum": ["haiku", "sonnet", "opus"]},
                         "reason": {"type": "string"}},
          "required": ["tier"]}

RANK = {"haiku": 0, "sonnet": 1, "opus": 2}


def annot_gpt(prompt):
    txt = gpt(ANNOT_SYS, ANNOT_USER.format(prompt), temperature=0.0)
    return loads_lenient(txt)["tier"]


def annot_pro(prompt):
    txt = gemini(ANNOT_SYS, ANNOT_USER.format(prompt), model="gemini-2.5-pro",
                 schema=SCHEMA, temperature=0.0)
    return loads_lenient(txt)["tier"]


def label_one(row):
    p = row["prompt"]
    a = b = None
    try:
        a = annot_gpt(p)
    except Exception as e:
        a = f"ERR:{str(e)[:30]}"
    try:
        b = annot_pro(p)
    except Exception as e:
        b = f"ERR:{str(e)[:30]}"
    return {**row, "label_gpt": a, "label_pro": b}


def cohen_kappa(pairs):
    """3-class Cohen's kappa over (a,b) where both in RANK."""
    valid = [(a, b) for a, b in pairs if a in RANK and b in RANK]
    n = len(valid)
    if not n:
        return 0.0, 0
    po = sum(1 for a, b in valid if a == b) / n
    classes = ("haiku", "sonnet", "opus")
    pe = 0.0
    for c in classes:
        pa = sum(1 for a, _ in valid if a == c) / n
        pb = sum(1 for _, b in valid if b == c) / n
        pe += pa * pb
    kappa = (po - pe) / (1 - pe) if pe < 1 else 1.0
    return kappa, n


def main():
    cands = [json.loads(l) for l in CAND.read_text().splitlines() if l.strip()]
    print(f"annotating {len(cands)} candidates with 2 independent families...")

    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        labeled = list(ex.map(label_one, cands))

    with FULL.open("w") as f:
        for r in labeled:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    pairs = [(r["label_gpt"], r["label_pro"]) for r in labeled]
    kappa, nvalid = cohen_kappa(pairs)
    agree = [r for r in labeled if r["label_gpt"] == r["label_pro"] and r["label_gpt"] in RANK]
    disagree = [r for r in labeled if r not in agree]

    # write ground-truth dataset (agreed only)
    with GOLD.open("w") as f:
        for r in agree:
            f.write(json.dumps({"id": r["id"], "lang": r["lang"], "source": r["source"],
                                "prompt": r["prompt"], "truth": r["label_gpt"]},
                               ensure_ascii=False) + "\n")

    # distribution of ground truth
    dist = {"haiku": 0, "sonnet": 0, "opus": 0}
    for r in agree:
        dist[r["label_gpt"]] += 1
    by_lang = {}
    for r in agree:
        by_lang.setdefault(r["lang"], {"haiku": 0, "sonnet": 0, "opus": 0})
        by_lang[r["lang"]][r["label_gpt"]] += 1

    print("\n" + "=" * 64)
    print(f"raw agreement: {len(agree)}/{len(labeled)} = {len(agree)/len(labeled)*100:.1f}%")
    print(f"Cohen's kappa (3-class): {kappa:.3f}   (n_valid={nvalid})")
    print(f"ground-truth set size: {len(agree)}")
    print(f"truth distribution: {dist}")
    print(f"by lang: {by_lang}")
    print(f"\ndisagreements ({len(disagree)}) -> excluded from gold:")
    for r in disagree[:30]:
        print(f"  [{r['lang']}] gpt={r['label_gpt']:8} pro={r['label_pro']:8} {r['prompt'][:50]}")
    if len(disagree) > 30:
        print(f"  ... +{len(disagree)-30} more")


if __name__ == "__main__":
    main()
