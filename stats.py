#!/usr/bin/env python3
"""quota-router stats — Headroom-style token-savings report.

Reads the routing-decision log that judge.py writes (one JSONL line per
prompt) and reports how many **Opus-equivalent tokens** the router saved —
per day and in total. With no log yet, `--project` estimates savings from a
task-mix so you get a number on day one.

Savings model (identical cost model to benchmark/README):

    relative per-token quota cost:   haiku 1x · sonnet 3x · opus 5x
    one task ~ E tokens              (est_tokens_per_task in your config)

    routing a task DOWN instead of letting Opus do it saves, in
    Opus-equivalent tokens (OTE, where 1 OTE = the quota cost of 1 Opus token):
        haiku   E*(5-1)/5 = 0.8 E
        sonnet  E*(5-3)/5 = 0.4 E
        opus    0

Only rows actually delegated to a worker are booked as savings — an
opus-tier prompt, or a tier excluded by delegate_tiers (e.g. sonnet under
opus[1m]), is recorded with delegated=null and saves nothing. So the number
reflects what the router really offloaded on THIS machine, not an ideal.

Usage
    python3 stats.py                      # report from the log
    python3 stats.py --log PATH           # explicit log file
    python3 stats.py --tokens 90000       # override E
    python3 stats.py --project --per-day 40 --mix dev     # projection
    python3 stats.py --project --per-day 40 --h .5 --s .35 --o .15
"""
import argparse
import json
import pathlib
import sys

HOME = pathlib.Path.home()

# Opus-equivalent tokens saved per task, per delegated tier, as a fraction of E.
# Derived from the haiku 1x / sonnet 3x / opus 5x cost model: (5 - rate) / 5.
SAVE_FRAC = {"haiku": 0.8, "sonnet": 0.4, "opus": 0.0}

# Named task mixes (haiku, sonnet, opus fractions). The implied savings rate
# 0.8*h + 0.4*s reproduces the benchmark's by-mix numbers within rounding.
MIXES = {
    "balanced": (1 / 3, 1 / 3, 1 / 3),   # ~40%   (benchmark 39.8%)
    "dev":      (0.50, 0.35, 0.15),      # ~54%   (benchmark 53.7%)
    "lookup":   (0.65, 0.20, 0.15),      # ~60%   (benchmark 59.6%)
    "arch":     (0.20, 0.30, 0.50),      # ~28%   (benchmark 27.9%)
}


def load_cfg() -> dict:
    try:
        return json.loads((HOME / ".claude" / "model-router.json").read_text())
    except Exception:
        return {}


def fmt(n: float) -> str:
    """Human token count: 1.2M / 940K / 512."""
    n = round(n)
    if abs(n) >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if abs(n) >= 1_000:
        return f"{n / 1_000:.0f}K"
    return str(n)


def read_log(path: pathlib.Path) -> list[dict]:
    rows = []
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    except FileNotFoundError:
        return []
    return rows


def report(rows: list[dict], E: float, scope: str | None = None) -> None:
    if scope:
        print(f"scope: {scope}\n")
    if not rows:
        print("no routing decisions logged yet.\n"
              "use the router for a while, or run with --project for an estimate.")
        return

    by_day: dict[str, dict] = {}
    tot = {"prompts": 0, "haiku": 0, "sonnet": 0, "opus_direct": 0, "saved": 0.0}
    for r in rows:
        day = (r.get("ts") or "")[:10] or "?"
        d = by_day.setdefault(day, {"prompts": 0, "haiku": 0, "sonnet": 0,
                                    "opus_direct": 0, "saved": 0.0})
        deleg = r.get("delegated")
        d["prompts"] += 1
        tot["prompts"] += 1
        if deleg in ("haiku", "sonnet"):
            d[deleg] += 1
            tot[deleg] += 1
            s = SAVE_FRAC[deleg] * E
            d["saved"] += s
            tot["saved"] += s
        else:
            d["opus_direct"] += 1
            tot["opus_direct"] += 1

    days = sorted(by_day)
    all_opus = tot["prompts"] * E  # what every prompt on Opus would have cost
    pct = (tot["saved"] / all_opus * 100) if all_opus else 0.0

    print(f"quota-router  ·  E = {fmt(E)} tokens/task  ·  haiku 1x / sonnet 3x / opus 5x\n")
    print(f"  {'day':<12}{'prompts':>8}{'haiku':>7}{'sonnet':>7}{'opus':>6}"
          f"{'OTE saved':>12}")
    for day in days:
        d = by_day[day]
        print(f"  {day:<12}{d['prompts']:>8}{d['haiku']:>7}{d['sonnet']:>7}"
              f"{d['opus_direct']:>6}{fmt(d['saved']):>12}")
    print("  " + "-" * 52)
    print(f"  {'total':<12}{tot['prompts']:>8}{tot['haiku']:>7}{tot['sonnet']:>7}"
          f"{tot['opus_direct']:>6}{fmt(tot['saved']):>12}")

    delegated = tot["haiku"] + tot["sonnet"]
    n_days = max(len(days), 1)
    print()
    print(f"  Opus-equivalent tokens saved:   {fmt(tot['saved'])}  "
          f"({pct:.0f}% of an all-Opus run of these {tot['prompts']} prompts)")
    print(f"  per day (avg over {n_days} day{'s' if n_days != 1 else ''}):     "
          f"{fmt(tot['saved'] / n_days)}")
    print(f"  context offloaded from Opus main loop: ~{fmt(delegated * E)} "
          f"({delegated} prompts ran on a worker, not in your Opus context)")


def project(per_day: float, mix: tuple[float, float, float], E: float,
            mix_name: str | None, delegate: set[str]) -> None:
    h, s, o = mix
    # Only tiers you actually delegate save quota. On opus[1m], delegate_tiers
    # is ["haiku"] (sonnet subagents inherit the [1m] flag and fail, upstream
    # #57249) — so sonnet-tier prompts fall through to Opus and save nothing.
    fr_h = SAVE_FRAC["haiku"] if "haiku" in delegate else 0.0
    fr_s = SAVE_FRAC["sonnet"] if "sonnet" in delegate else 0.0
    rate = fr_h * h + fr_s * s                       # OTE saved / (task*E)
    ideal = SAVE_FRAC["haiku"] * h + SAVE_FRAC["sonnet"] * s   # both tiers on
    saved_day = per_day * E * rate
    all_opus_day = per_day * E
    label = mix_name or f"custom {h:.0%}/{s:.0%}/{o:.0%}"
    deleg_str = "+".join(t for t in ("haiku", "sonnet") if t in delegate) or "none"
    print(f"projection  ·  {per_day:g} prompts/day  ·  mix '{label}' "
          f"(haiku {h:.0%} / sonnet {s:.0%} / opus {o:.0%})")
    print(f"             ·  E = {fmt(E)} tokens/task  ·  delegating: {deleg_str}\n")
    print(f"  savings rate (this machine):    {rate * 100:.0f}%  "
          f"of the all-Opus token spend")
    print(f"  Opus-equivalent tokens saved:")
    print(f"      per day:    {fmt(saved_day)}   (of {fmt(all_opus_day)} all-Opus)")
    print(f"      per week:   {fmt(saved_day * 7)}")
    print(f"      per month:  {fmt(saved_day * 30)}")
    if rate < ideal - 1e-9:
        gap = (ideal - rate) * all_opus_day
        print(f"\n  ⚠ sonnet tier is NOT delegating here (delegate_tiers={sorted(delegate)},"
              f" upstream #57249).\n    With sonnet delegation too, the rate rises to "
              f"{ideal * 100:.0f}% — an extra {fmt(gap)}/day.")
    print(f"\n  note: ideal-routing estimate. The benchmark measured 99.4% exact "
          f"routing,\n  which trims real savings by only ~0.2-0.4 percentage points. "
          f"Tune E with\n  --tokens or est_tokens_per_task in ~/.claude/model-router.json.")


def main() -> None:
    cfg = load_cfg()
    ap = argparse.ArgumentParser(description="quota-router token-savings report")
    ap.add_argument("--log", default=cfg.get("log_path") or
                    str(HOME / ".claude" / "quota-router-log.jsonl"))
    ap.add_argument("--tokens", type=float,
                    default=float(cfg.get("est_tokens_per_task", 75000)),
                    help="avg tokens per task (E)")
    ap.add_argument("--project", action="store_true", help="estimate from a task mix")
    ap.add_argument("--per-day", type=float, default=40.0)
    ap.add_argument("--mix", choices=list(MIXES), default="dev")
    ap.add_argument("--h", type=float, help="custom haiku fraction (with --s --o)")
    ap.add_argument("--s", type=float, help="custom sonnet fraction")
    ap.add_argument("--o", type=float, help="custom opus fraction")
    ap.add_argument("--all-tiers", action="store_true",
                    help="project as if both haiku+sonnet delegate (ignore delegate_tiers)")
    ap.add_argument("--session", help="report only this session_id")
    ap.add_argument("--last-session", action="store_true",
                    help="report only the most recently logged session (= your current one)")
    args = ap.parse_args()

    delegate = set(cfg.get("delegate_tiers", ["haiku", "sonnet"]))
    if args.all_tiers:
        delegate = {"haiku", "sonnet"}
    if args.project:
        if args.h is not None and args.s is not None and args.o is not None:
            total = args.h + args.s + args.o
            if total <= 0:
                print("fractions must sum to > 0", file=sys.stderr)
                sys.exit(2)
            mix = (args.h / total, args.s / total, args.o / total)
            project(args.per_day, mix, args.tokens, None, delegate)
        else:
            project(args.per_day, MIXES[args.mix], args.tokens, args.mix, delegate)
        return

    rows = read_log(pathlib.Path(args.log))
    scope = None
    if args.session:
        rows = [r for r in rows if r.get("session") == args.session]
        scope = f"session {args.session[:12]}…"
    elif args.last_session:
        tagged = [r for r in rows if r.get("session")]
        if tagged:
            sid = max(tagged, key=lambda r: r.get("ts", "")).get("session")
            rows = [r for r in rows if r.get("session") == sid]
            scope = f"session {sid[:12]}… (most recent)"
        else:
            rows = []
            scope = "no session-tagged rows yet (pre-session-logging entries are skipped)"
    report(rows, args.tokens, scope)


if __name__ == "__main__":
    main()
