#!/usr/bin/env python3
"""Quota router — difficulty-grading judge hook (UserPromptSubmit).

A cheap, fast EXTERNAL model (default: gemini-2.5-flash) grades each user
prompt into one of three tiers. For the haiku/sonnet tiers, the hook injects a
short delegation directive into the Opus main loop telling it to spawn a
model-pinned subagent (worker-haiku / worker-sonnet) and just relay the result
— so the tokens that do the actual work burn on a cheaper Claude model and your
Opus quota is preserved. For the opus tier, the hook injects nothing and Opus
handles the prompt directly.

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

SYS = """你是 Claude Code 的"任务难度分级器"。读用户的 prompt，判断该用哪一档模型执行。
三档：
- haiku：纯查找 / 机械操作。例：文件在哪、某函数干嘛、git commit、重命名、格式化、列清单、读某配置值。几乎零推理。
- sonnet：常规实现 / 修复。例：写一个函数或组件、修一个已经定位好的 bug、加单元测试、小重构、加分页。中等推理。
- opus：架构 / 设计 / 权衡 / 跨系统 / 安全审计 / 深度分析；以及任何"看起来短但需要深推理"的问题。

铁律（质量优先，宁可贵不可错）：
1. 拿不准就往高了选：haiku<sonnet<opus，不确定时升一档。
2. 短问题不等于简单。凡是问"正确性 / 并发 / 线程安全 / 死锁 / 性能复杂度能否优化 / 安全漏洞 / 为什么"的问题，无论多短，一律 opus。
3. 只有在"明确就是查找或机械操作"时才允许选 haiku。
4. 中文和英文同等对待，判断标准完全一致。
只输出 JSON。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "tier": {"type": "string", "enum": ["haiku", "sonnet", "opus"]},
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
    return obj.get("tier"), (obj.get("reason") or "")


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
    return obj.get("tier"), (obj.get("reason") or "")


def classify(prompt: str, cfg: dict, key: str):
    provider = cfg.get("judge_provider", "google")
    model = cfg["judge_model"]
    timeout = int(cfg.get("timeout", 4))
    base_url = cfg.get("judge_base_url", "")
    if provider == "openai-compatible":
        return classify_openai(prompt, model, key, timeout, base_url)
    return classify_google(prompt, model, key, timeout, base_url)


def build_directive(tier: str, agent: str, reason: str) -> str:
    label = {"haiku": "简单(查找/机械操作)", "sonnet": "常规(实现/修复)"}[tier]
    return (
        f"[模型路由器] 难度分级器(外部便宜模型，不消耗 Claude 额度)"
        f"把这条用户请求判为 **{tier}** 档：{label}。判定理由：{reason or '—'}\n\n"
        f"为节省 Opus 额度，请【优先委派】给子 agent 执行，而不是你(Opus)亲自做：\n"
        f"• 调用 Agent 工具，subagent_type=\"{agent}\"，把用户的完整请求原样交给它独立完成，"
        f"然后你只负责把它的结果转达给用户（必要时极简补充/核对），不要自己再重做一遍。\n\n"
        f"质量兜底（重要）：\n"
        f"• 若你检视后认为这条其实需要超出 {tier} 档的深度推理"
        f"（架构/设计/跨系统/并发·线程安全·死锁/安全审计/复杂权衡），可无视本指令、自己直接处理。"
        f"判断从严：只有明显被低估时才接管。\n"
        f"• 若这条根本不是一个可独立委派的任务（对上一轮的追问/确认/闲聊/“继续”/纯讨论），"
        f"直接自己回应，不要委派。"
    )


def log_decision(cfg: dict, judged: str, delegated, prompt_len: int,
                 session_id: str = "") -> None:
    """Append one routing decision to the JSONL log. Fail-silent.

    Privacy: the prompt TEXT is never written — only its character count.
    `delegated` is the tier actually offloaded to a subagent, or None when
    Opus ends up handling the prompt itself (opus tier, or a tier excluded
    from delegate_tiers). stats.py books savings only on delegated rows.
    `session_id` (from the hook input) lets stats.py report a single
    session's savings, e.g. `stats.py --last-session`.
    """
    if not cfg.get("log_enabled", True):
        return
    try:
        path = cfg.get("log_path") or str(HOME / ".claude" / "quota-router-log.jsonl")
        rec = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "judged": judged,
            "delegated": delegated,
            "chars": int(prompt_len),
            "session": session_id or "",
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        return  # telemetry must never break the hook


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
    if not cfg.get("enabled", True):
        return
    if len(prompt) < int(cfg.get("min_chars", 0)):
        return

    key = get_key(cfg.get("judge_api_key_env", "GOOGLE_GENAI_API_KEY"))
    if not key:
        return  # fail-open

    try:
        tier, reason = classify(prompt, cfg, key)
    except Exception:
        return  # fail-open -> Opus handles it as usual

    if tier not in ("haiku", "sonnet", "opus"):
        return  # unknown label -> Opus handles; nothing meaningful to record

    delegate = cfg.get("delegate_tiers", ["haiku", "sonnet"])
    agent = cfg.get("tier_agent", {}).get(tier)
    will_delegate = (tier in delegate) and bool(agent)

    # record the decision (fail-silent) BEFORE emitting, so stats.py can
    # aggregate real savings. Opus-tier and non-delegated rows are logged too
    # (delegated=None) so the mix and total volume stay honest.
    log_decision(cfg, tier, tier if will_delegate else None, len(prompt), session_id)

    if not will_delegate:
        return  # opus tier / non-delegated tier -> Opus handles directly

    out = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": build_directive(tier, agent, reason),
        }
    }
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
