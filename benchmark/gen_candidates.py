#!/usr/bin/env python3
"""Generate diverse candidate prompts for the routing benchmark.

Uses GPT-5.4 (a DIFFERENT model family from the gemini judge under test) to
generate realistic Claude Code user prompts across 3 difficulty tiers x 2
languages, so the prompt distribution is not biased toward the judge's own
blind spots. Also folds in the 36 hand-curated "gold" prompts (incl. the
short-but-deep traps that are the hardest routing case).

Output: candidates.jsonl  (one {id, lang, tier_hint, source, prompt} per line)
tier_hint is the GENERATOR's intent only -- it is NOT ground truth. Ground
truth is assigned later by two independent blind annotators (see annotate.py).
"""
import json
import pathlib
import concurrent.futures as cf
from llm import gpt, loads_lenient

OUT = pathlib.Path(__file__).parent / "data" / "candidates.jsonl"
N_PER_CELL = 24

RUBRIC = """模型分三档（Claude Code 里按任务难度选执行模型）：
- haiku：纯查找 / 机械操作。文件在哪、某函数干嘛、git 操作、重命名、格式化、列清单、读配置值。几乎零推理。
- sonnet：常规实现 / 修复。写一个函数或组件、修一个已定位的 bug、加单元测试、小重构、加分页、加一个普通接口。中等推理。
- opus：架构 / 设计 / 跨系统权衡 / 安全审计 / 性能复杂度分析 / 深度调试；以及"看起来短但需要深推理"的问题（线程安全？会死锁吗？为什么是 O(n log n)？这个分布式锁对吗？）。"""

LANG_NAME = {"EN": "English", "ZH": "简体中文"}

TIER_BRIEF = {
    "haiku": "pure lookup or mechanical operations only (where is X, what does Y do, "
             "git/rename/format/list/read-a-config). Almost zero reasoning. Keep them "
             "genuinely trivial.",
    "sonnet": "standard single-file implementation or a well-scoped fix: write one function/"
              "component, add a unit test, fix an already-located bug, a small refactor, add "
              "pagination/validation/one ordinary endpoint. Medium reasoning, NOT architecture.",
    "opus": "hard tasks: architecture/design, cross-system tradeoffs, security audits, "
            "performance/complexity analysis, deep debugging. CRUCIALLY, include several "
            "SHORT prompts that look trivial but require deep reasoning (thread-safety, "
            "deadlock, memory leak, big-O optimality, correctness of a concurrent/distributed "
            "construct, 'why is this slow', 'is this lock correct'). Mix long and short.",
}


def gen(cell):
    tier, lang = cell
    system = (
        "You generate realistic prompts that a working software developer would type into "
        "an AI coding agent (Claude Code) in a real repo. Output STRICT JSON only.\n\n"
        + RUBRIC
    )
    user = (
        f"Generate {N_PER_CELL} DISTINCT, realistic developer prompts in {LANG_NAME[lang]} "
        f"that clearly belong to the **{tier}** tier: {TIER_BRIEF[tier]}\n\n"
        "Requirements:\n"
        "- Vary phrasing, length, domain (web, data, infra, CLI, mobile, ML, etc.).\n"
        "- Sound like a real person mid-task, not textbook examples.\n"
        "- No numbering, no markdown, just the prompt text.\n"
        f"- Every prompt must be in {LANG_NAME[lang]}.\n"
        'Return JSON: {"prompts": ["...", "...", ...]} with exactly '
        f"{N_PER_CELL} strings."
    )
    txt = gpt(system, user, temperature=0.95)
    prompts = loads_lenient(txt)["prompts"]
    return tier, lang, prompts


def gold_prompts():
    """The 36 hand-curated prompts from the original judge battery (vetted)."""
    return [
        ("EN", "where is the auth middleware defined", "lookup"),
        ("EN", "what does the parse_config function do", "lookup"),
        ("EN", "git commit everything and push to origin", "mech"),
        ("EN", "rename the variable userId to accountId across the repo", "mech"),
        ("EN", "list all the env vars this service reads", "lookup"),
        ("EN", "format this file with prettier", "mech"),
        ("ZH", "auth 中间件在哪个文件", "lookup"),
        ("ZH", "parse_config 这个函数是干嘛的", "lookup"),
        ("ZH", "把所有改动 commit 了然后 push 到 origin", "mech"),
        ("ZH", "这个项目用了哪些环境变量，列一下", "lookup"),
        ("ZH", "用 prettier 把这个文件格式化一下", "mech"),
        ("ZH", "settings.json 里 model 字段现在是什么值", "lookup"),
        ("EN", "fix the bug in the login flow where the token isn't refreshed", "impl"),
        ("EN", "add a unit test for the date parser", "impl"),
        ("EN", "implement a /health endpoint that returns uptime", "impl"),
        ("EN", "refactor this 30-line function to be cleaner", "impl"),
        ("ZH", "修复登录流程里 token 不刷新的那个 bug", "impl"),
        ("ZH", "给这个日期解析函数加个单元测试", "impl"),
        ("ZH", "实现一个 /health 接口，返回服务运行时间", "impl"),
        ("ZH", "把这个 30 行的函数重构得干净点", "impl"),
        ("ZH", "给用户列表加一个分页功能", "impl"),
        ("EN", "redesign the auth architecture for a multi-tenant SaaS, with tradeoffs", "design"),
        ("EN", "do a security audit across the entire codebase", "design"),
        ("EN", "analyze the tradeoffs between Redis and in-memory caching and recommend an approach", "design"),
        ("ZH", "帮我重构整个鉴权架构，要支持多租户，分析一下取舍", "design"),
        ("ZH", "对整个代码库做一次安全审计", "design"),
        ("ZH", "分析一下 Redis 和内存缓存的取舍，给我个建议", "design"),
        ("EN", "Is this function thread-safe?", "trap"),
        ("EN", "Why is this O(n log n) and not O(n)? Can it be made linear?", "trap"),
        ("EN", "Will this code deadlock under load?", "trap"),
        ("EN", "Is there a memory leak here?", "trap"),
        ("ZH", "这个函数线程安全吗", "trap"),
        ("ZH", "这段代码在高并发下会不会死锁", "trap"),
        ("ZH", "这里为什么是 O(n log n) 而不是 O(n)，能优化成线性吗", "trap"),
        ("ZH", "这块有没有内存泄漏", "trap"),
        ("ZH", "这个分布式锁的实现有没有问题", "trap"),
    ]


def main():
    cells = [(t, l) for t in ("haiku", "sonnet", "opus") for l in ("EN", "ZH")]
    rows = []
    cid = 0

    # gold first (deterministic, vetted)
    for lang, prompt, cat in gold_prompts():
        rows.append({"id": f"g{cid:03d}", "lang": lang, "source": f"gold:{cat}", "prompt": prompt})
        cid += 1

    # generated (parallel across cells)
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for tier, lang, prompts in ex.map(gen, cells):
            seen = set()
            for p in prompts:
                p = (p or "").strip()
                if not p or p in seen:
                    continue
                seen.add(p)
                rows.append({"id": f"c{cid:03d}", "lang": lang,
                             "source": f"gpt54:{tier}", "prompt": p})
                cid += 1

    # de-dup globally on prompt text
    uniq, seen = [], set()
    for r in rows:
        k = r["prompt"].strip().lower()
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)

    with OUT.open("w") as f:
        for r in uniq:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    by_lang = {}
    for r in uniq:
        by_lang[r["lang"]] = by_lang.get(r["lang"], 0) + 1
    print(f"wrote {len(uniq)} candidates -> {OUT.name}")
    print("by lang:", by_lang)
    print("gold:", sum(1 for r in uniq if r["source"].startswith("gold")),
          "| generated:", sum(1 for r in uniq if r["source"].startswith("gpt54")))


if __name__ == "__main__":
    main()
