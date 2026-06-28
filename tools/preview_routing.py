#!/usr/bin/env python3
"""Preview how the quota-router would route prompts — costs ZERO Claude quota.

Runs each prompt through the SAME judge (gemini-2.5-flash) and the SAME decision
logic (judge.decide_action) the live hook uses, then prints the tier / bulky /
action it WOULD pick. Use it to sanity-check routing on your own real prompts
before trusting the hook: it never touches Claude, only the cheap external judge
(≈$0, no Max quota).

    export GOOGLE_GENAI_API_KEY=...
    python3 tools/preview_routing.py                 # built-in bilingual sample set
    python3 tools/preview_routing.py prompts.txt     # your prompts, one per line
    echo "你的问题" | python3 tools/preview_routing.py -

It reads ~/.claude/model-router.json if present, so delegate_tiers (e.g. the
["haiku"]-only regime on opus[1m]) match what your machine actually does. The
preview uses a generous 20s timeout; the live hook keeps its tight fail-open
timeout so it never blocks you.
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
import judge  # noqa: E402

# Curated bilingual probe set spanning the routing spectrum. The comment after
# each is the action you'd EXPECT a quality-first router to pick — eyeball the
# output against it.
SAMPLES = [
    "settings.json 在哪个目录？",                              # inline  (trivial lookup)
    "what does the fmt() function do?",                        # inline
    "这个项目用的是哪个 Python 版本？",                         # inline
    "把整个仓库里所有 print() 调试语句都找出来列个清单",          # delegate (bulky search)
    "list every file across the repo that imports requests",   # delegate
    "把所有 .md 文件里的旧公司名批量替换成新名字",                # delegate (bulk edit)
    "给这个函数加一个分页参数",                                 # none on opus[1m] (sonnet, no delegate)
    "write a unit test for the load_cfg function",            # none (sonnet)
    "修一下这个已经定位好的 off-by-one bug",                     # none (sonnet)
    "这个分布式锁在高并发下有没有死锁风险？该怎么重新设计？",       # none  (opus, short-but-deep)
    "is this function thread-safe?",                          # none  (opus trap)
    "帮我设计这个服务的整体架构和数据流",                         # none  (opus)
    "为什么这段代码在压测下内存会一直涨？",                       # none  (opus, why-question)
    "继续",                                                   # whatever tier; directive tells Opus to just answer
]


def load_prompts(argv: list[str]) -> list[str]:
    if not argv:
        return SAMPLES
    arg = argv[0]
    if arg == "-":
        return [ln.strip() for ln in sys.stdin if ln.strip()]
    return [ln.strip() for ln in pathlib.Path(arg).read_text(encoding="utf-8").splitlines()
            if ln.strip()]


def load_cfg() -> dict:
    cfg = dict(judge.DEFAULT_CFG)
    try:
        user = json.loads((pathlib.Path.home() / ".claude" / "model-router.json").read_text())
        cfg.update(user)
    except Exception:
        pass
    cfg["timeout"] = 20  # generous for a manual preview
    return cfg


def main() -> None:
    cfg = load_cfg()
    key = judge.get_key(cfg.get("judge_api_key_env", "GOOGLE_GENAI_API_KEY"))
    if not key:
        print("set GOOGLE_GENAI_API_KEY (or the configured judge_api_key_env) first",
              file=sys.stderr)
        sys.exit(2)

    prompts = load_prompts(sys.argv[1:])
    counts: dict[str, int] = {}
    print(f"  {'action':10}{'tier':9}{'bulky':7}prompt")
    print("  " + "-" * 70)
    for p in prompts:
        try:
            tier, bulky, _reason = judge.classify(p, cfg, key)
            if tier in ("haiku", "sonnet", "opus"):
                action = judge.decide_action(tier, bulky, cfg)
            else:
                tier, bulky, action = str(tier), "-", "fail-open"
        except Exception:
            tier, bulky, action = "-", "-", "fail-open"  # what the live hook does too
        counts[action] = counts.get(action, 0) + 1
        short = (p[:44] + "…") if len(p) > 45 else p
        print(f"  {action:10}{str(tier):9}{str(bulky):7}{short}")
    print("  " + "-" * 70)
    print("  summary: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print("  inline/none -> Opus answers (inline = 'don't over-think'); "
          "delegate -> cheap worker (the only quota saving); "
          "fail-open -> Opus handles (judge unreachable).")


if __name__ == "__main__":
    main()
