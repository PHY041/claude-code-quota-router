#!/usr/bin/env python3
"""Quota router — task-shape judge hook (UserPromptSubmit).

A cheap, fast EXTERNAL model (default: gemini-2.5-flash) reads each user prompt
and returns two independent judgments: a difficulty tier (haiku/sonnet/opus)
and whether the task is "bulky" (needs a lot of throwaway intermediate work but
yields a small, easy-to-check result). From those, the hook picks ONE action
and injects (or withholds) a directive for the Opus main loop:

  • delegate — a bulky task on a delegatable tier: spawn a model-pinned
    subagent (worker-haiku / worker-sonnet), let it burn the cheap tokens, and
    just relay its small result. This is the only action that saves quota.
  • inline   — a trivial haiku lookup: tell Opus to answer directly and
    concisely, WITHOUT extended thinking and WITHOUT spawning a subagent.
    Delegating a one-step lookup costs MORE (spawn + relay overhead, all at the
    5× Opus rate) than it saves, and the "should I delegate / how" meta-decision
    is itself what was triggering spurious extended thinking on simple prompts.
  • none     — opus-tier work, or medium work that should stay on Opus: inject
    nothing and let Opus handle it normally (with thinking).

The routing axis is task SHAPE — how much throwaway work + how trustable the
result — not difficulty alone: difficulty picks the tier, bulkiness picks
whether offloading actually pays off.

Design guarantees
- The judge runs on an EXTERNAL model -> classification cost ≈ 0 and it consumes
  ZERO Claude subscription quota.
- It only ever routes DOWN; Opus is the floor. The directive explicitly lets
  Opus override and take over if it judges the task was under-graded.
- Fail-open: any error / timeout / missing key -> print nothing -> Opus handles
  the prompt as usual. The router can never block you and can never silently
  send a hard task to a weak model by failing.
- The API key is read from an environment variable only. No keys are hardcoded
  and no personal config files are read.

Exit convention: always exit 0. To route down, print one hookSpecificOutput
JSON object; otherwise print nothing.
"""
import json
import sys
import os
import datetime
import urllib.request
import pathlib

HOME = pathlib.Path.home()

DEFAULT_CFG = {
    "enabled": True,
    # "google" (Gemini, default) or "openai-compatible" (any /chat/completions endpoint)
    "judge_provider": "google",
    "judge_model": "gemini-2.5-flash",
    # env var that holds the judge API key
    "judge_api_key_env": "GOOGLE_GENAI_API_KEY",
    # only used by the openai-compatible provider, e.g. "https://api.openai.com/v1"
    "judge_base_url": "",
    "tier_agent": {"haiku": "worker-haiku", "sonnet": "worker-sonnet"},
    # which tiers are actually delegated to a subagent. Drop "sonnet" here if your
    # main loop runs at 1M context (opus[1m]): a sonnet-pinned subagent inherits the
    # [1m] flag and fails because sonnet[1m] is a separate paid SKU. haiku has no 1M
    # tier so the flag is dropped and haiku delegation always works. See README.
    "delegate_tiers": ["haiku", "sonnet"],
    "timeout": 4,
    "min_chars": 0,
    # --- savings telemetry (read by stats.py) ---
    # log one JSONL line per routing decision so daily token savings can be
    # computed. The prompt TEXT is never written — only its char count.
    "log_enabled": True,
    "log_path": "",  # "" -> ~/.claude/quota-router-log.jsonl
    # avg tokens a single task consumes on its worker model. Used only by
    # stats.py to convert routing decisions into "Opus-equivalent tokens
    # saved". Default is the measured case-study figure (~75K on a
    # repo-exploration task on this machine); tune to your own usage.
    "est_tokens_per_task": 75000,
}

SYS = """你是 Claude Code 的"任务分级器"。读用户的 prompt，输出两个独立判断：难度档 tier，以及是否重活 bulky。

【一】难度档 tier —— 决定需要多强的推理：
- haiku：纯查找 / 机械操作。例：文件在哪、某函数干嘛、git commit、重命名、格式化、列清单、读某配置值。几乎零推理。
- sonnet：常规实现 / 修复。例：写一个函数或组件、修一个已经定位好的 bug、加单元测试、小重构、加分页。中等推理。
- opus：架构 / 设计 / 权衡 / 跨系统 / 安全审计 / 深度分析；以及任何"看起来短但需要深推理"的问题。

难度铁律（质量优先，宁可贵不可错）：
1. 拿不准就往高了选：haiku<sonnet<opus，不确定时升一档。
2. 短问题不等于简单。凡是问"正确性 / 并发 / 线程安全 / 死锁 / 性能复杂度能否优化 / 安全漏洞 / 为什么"的问题，无论多短，一律 opus。
3. 只有在"明确就是查找或机械操作"时才允许选 haiku。
4. 中文和英文同等对待，判断标准完全一致。

【二】是否重活 bulky —— 决定该不该把活外包给子 agent（与难度档独立）：
关键只看一件事：干这活会不会把**大量内容灌进主模型的上下文**。会灌 → 外包给便宜子 agent 划算，主模型只收一个小结果；不会灌 → 主模型自己一步做完最省，开子 agent 的 boot 开销反而更亏。
- bulky=true：过程要把**大量中间内容**拉进来——读多个文件的正文、全仓批量改动、跑一长串命令、或最终要**列出很多条**结果（"列出所有…/给我完整清单"且条目很多）。
- bulky=false：**一两条命令就能拿到、且结果很短**的任务——哪怕它概念上要搜全仓。例：「X 定义在哪个文件」(一行结果)、查一个配置值、看某一个函数、回答一个简短问题。
铁律：单次 grep/find 且结果很短（定位一个东西、查一个值）→ bulky=false，即使它要扫全仓。只有当需要读很多文件正文、或结果是一长串清单时，才 bulky=true。
判断 bulky 只看"会往主模型上下文灌多少内容"，不看难度。

只输出 JSON。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "tier": {"type": "string", "enum": ["haiku", "sonnet", "opus"]},
        "bulky": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["tier"],
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CFG)
    try:
        user = json.loads((HOME / ".claude" / "model-router.json").read_text())
        if isinstance(user, dict):
            cfg.update(user)
    except Exception:
        pass
    return cfg


def get_key(env_var: str) -> str | None:
    k = os.environ.get(env_var)
    return k.strip() if k else None


def classify_google(prompt: str, model: str, key: str, timeout: int, base_url: str):
    base = base_url or "https://generativelanguage.googleapis.com/v1beta"
    url = f"{base.rstrip('/')}/models/{model}:generateContent?key={key}"
    body = {
        "systemInstruction": {"parts": [{"text": SYS}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
        },
    }
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    txt = d["candidates"][0]["content"]["parts"][0]["text"]
    obj = json.loads(txt)
    return obj.get("tier"), bool(obj.get("bulky", False)), (obj.get("reason") or "")


def classify_openai(prompt: str, model: str, key: str, timeout: int, base_url: str):
    base = base_url or "https://api.openai.com/v1"
    url = f"{base.rstrip('/')}/chat/completions"
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYS},
                     {"role": "user", "content": prompt}],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    txt = d["choices"][0]["message"]["content"]
    obj = json.loads(txt)
    return obj.get("tier"), bool(obj.get("bulky", False)), (obj.get("reason") or "")


def classify(prompt: str, cfg: dict, key: str):
    provider = cfg.get("judge_provider", "google")
    model = cfg["judge_model"]
    timeout = int(cfg.get("timeout", 4))
    base_url = cfg.get("judge_base_url", "")
    if provider == "openai-compatible":
        return classify_openai(prompt, model, key, timeout, base_url)
    return classify_google(prompt, model, key, timeout, base_url)


def build_directive(tier: str, agent: str, reason: str) -> str:
    """Delegate directive — used only for BULKY tasks worth offloading.

    The task involves a lot of throwaway intermediate work (broad search /
    many-file read / bulk edits) but a small, checkable result, so handing it
    whole to a cheap worker and relaying its output is a net quota win.
    """
    label = {"haiku": "查找/机械操作", "sonnet": "实现/修复"}[tier]
    return (
        f"[模型路由器] 外部分级器（不消耗 Claude 额度）判定：这是一条 **{tier} 档·重活**"
        f"（{label}；过程要翻动大量中间内容，但最终结果小而好核对）。判定理由：{reason or '—'}\n\n"
        f"为节省 Opus 额度，请把它**整体委派**给子 agent，而不是你(Opus)自己翻：\n"
        f"• 调用 Agent 工具，subagent_type=\"{agent}\"，把用户的完整请求原样交给它独立完成；"
        f"它干完后你只转达结果（必要时极简核对），不要自己再重做一遍。\n\n"
        f"例外（从严判断，只在明显被低估时才接管）：\n"
        f"• 若你检视后认为它其实需要超出 {tier} 档的深度推理"
        f"（架构/设计/跨系统/并发·线程安全·死锁/安全审计/复杂权衡），可无视本指令、自己直接处理。\n"
        f"• 若它根本不是可独立委派的任务（对上一轮的追问/确认/闲聊/“继续”/纯讨论），"
        f"直接自己回应，不要委派。"
    )


def build_inline_directive(reason: str) -> str:
    """Inline directive — used for TRIVIAL one-step lookups.

    Tells Opus to answer directly and shallowly: no extended thinking, no
    subagent. This both avoids the spawn/relay overhead (which would exceed the
    saving on a tiny task) and suppresses the spurious over-thinking that a
    vague "should I delegate?" directive was triggering. It is an imperative,
    not a decision — Opus has nothing to weigh.
    """
    return (
        f"[模型路由器] 外部分级器（不消耗 Claude 额度）判定：这是一条**简单的查找/机械操作**，"
        f"一步就能拿到结果。判定理由：{reason or '—'}\n\n"
        f"请**直接、简短作答**：不要展开扩展思考（extended thinking），不要开子 agent，"
        f"不要读多余文件——一步到位给出结果即可。\n"
        f"例外：若你发现它其实没那么简单（涉及正确性/并发/安全/架构等），忽略本提示、按需深入。"
    )


def log_decision(cfg: dict, judged: str, delegated, prompt_len: int,
                 session_id: str = "", action: str = "none") -> None:
    """Append one routing decision to the JSONL log. Fail-silent.

    Privacy: the prompt TEXT is never written — only its character count.
    `delegated` is the tier actually offloaded to a subagent, or None when
    Opus ends up handling the prompt itself (opus tier, an inline lookup, or a
    tier excluded from delegate_tiers). stats.py books savings only on
    delegated rows. `action` records which branch fired
    (delegate / inline / none) for observability — stats.py ignores unknown
    fields, so this stays backward-compatible. `session_id` (from the hook
    input) lets stats.py report a single session's savings.
    """
    if not cfg.get("log_enabled", True):
        return
    try:
        path = cfg.get("log_path") or str(HOME / ".claude" / "quota-router-log.jsonl")
        rec = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "judged": judged,
            "delegated": delegated,
            "action": action,
            "chars": int(prompt_len),
            "session": session_id or "",
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        return  # telemetry must never break the hook


def decide_action(tier: str, bulky: bool, cfg: dict) -> str:
    """Map the judge's (tier, bulky) verdict to one routing action.

    Pure and side-effect-free so the preview tool (tools/preview_routing.py)
    can test the EXACT logic the live hook runs, with no duplication/drift.

      delegate -> a bulky task on a delegatable tier: offload to a worker
                  (the only action that saves quota).
      inline   -> a trivial haiku lookup: tell Opus to answer directly, with
                  no extended thinking and no subagent (spawn/relay would cost
                  more than it saves, and this is what kills the over-thinking).
      none     -> opus tier, or medium/undelegatable work: inject nothing,
                  Opus handles it normally (with thinking).
    """
    delegate = cfg.get("delegate_tiers", ["haiku", "sonnet"])
    agent = cfg.get("tier_agent", {}).get(tier)
    can_delegate = (tier in delegate) and bool(agent)
    if tier == "opus":
        return "none"
    if bulky and can_delegate:
        return "delegate"
    if tier == "haiku":
        return "inline"
    return "none"  # sonnet that isn't a delegatable bulky task


def main() -> None:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return
    prompt = (data.get("prompt") or "").strip()
    session_id = data.get("session_id") or ""
    if not prompt:
        return
    # skip: slash commands, system injections, manual-bypass prefix ~
    if prompt[0] in ("/", "<", "~"):
        return

    cfg = load_config()
    # per-process kill switch: export QUOTA_ROUTER_OFF=1 to disable the router for
    # one shell/session without touching config (fail-open, identical to enabled=false).
    if not cfg.get("enabled", True) or os.environ.get("QUOTA_ROUTER_OFF"):
        return
    if len(prompt) < int(cfg.get("min_chars", 0)):
        return

    key = get_key(cfg.get("judge_api_key_env", "GOOGLE_GENAI_API_KEY"))
    if not key:
        return  # fail-open

    try:
        tier, bulky, reason = classify(prompt, cfg, key)
    except Exception:
        return  # fail-open -> Opus handles it as usual

    if tier not in ("haiku", "sonnet", "opus"):
        return  # unknown label -> Opus handles; nothing meaningful to record

    agent = cfg.get("tier_agent", {}).get(tier)
    action = decide_action(tier, bulky, cfg)  # delegate / inline / none

    # record the decision (fail-silent) BEFORE emitting, so stats.py can
    # aggregate real savings. Inline / none rows are logged with
    # delegated=None (they book zero savings) so the mix stays honest.
    delegated = tier if action == "delegate" else None
    log_decision(cfg, tier, delegated, len(prompt), session_id, action)

    if action == "delegate":
        ctx = build_directive(tier, agent, reason)
    elif action == "inline":
        ctx = build_inline_directive(reason)
    else:
        return  # nothing to inject -> Opus handles directly

    out = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": ctx,
        }
    }
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
