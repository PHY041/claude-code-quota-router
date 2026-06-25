#!/usr/bin/env bash
# Install the quota router into your Claude Code user config (~/.claude).
#
# What it does:
#   1. copies the judge hook   -> ~/.claude/hooks/quota-router/judge.py
#   2. copies the two workers   -> ~/.claude/agents/worker-{haiku,sonnet}.md
#   3. copies the example config -> ~/.claude/model-router.json   (only if absent)
#   4. registers the UserPromptSubmit hook in ~/.claude/settings.json
#      (idempotent; a timestamped backup is written first)
#
# It NEVER writes any API key. You export GOOGLE_GENAI_API_KEY yourself.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLAUDE="${HOME}/.claude"
HOOK_DIR="${CLAUDE}/hooks/quota-router"

echo "==> installing from ${REPO}"
mkdir -p "${HOOK_DIR}" "${CLAUDE}/agents"

cp "${REPO}/hooks/judge.py" "${HOOK_DIR}/judge.py"
echo "    hook    -> ${HOOK_DIR}/judge.py"

cp "${REPO}/stats.py" "${HOOK_DIR}/stats.py"
echo "    stats   -> ${HOOK_DIR}/stats.py"

cp "${REPO}/agents/worker-haiku.md"  "${CLAUDE}/agents/worker-haiku.md"
cp "${REPO}/agents/worker-sonnet.md" "${CLAUDE}/agents/worker-sonnet.md"
echo "    agents  -> ${CLAUDE}/agents/worker-{haiku,sonnet}.md"

if [ -f "${CLAUDE}/model-router.json" ]; then
  echo "    config  -> ${CLAUDE}/model-router.json already exists, left untouched"
else
  cp "${REPO}/config/model-router.example.json" "${CLAUDE}/model-router.json"
  echo "    config  -> ${CLAUDE}/model-router.json (from example)"
fi

# Merge the hook into settings.json (backup + idempotent), via python3.
python3 - "$CLAUDE" <<'PY'
import json, os, sys, pathlib, datetime
claude = pathlib.Path(sys.argv[1])
sp = claude / "settings.json"
cmd = 'python3 "$HOME/.claude/hooks/quota-router/judge.py"'
data = {}
if sp.exists():
    try:
        data = json.loads(sp.read_text())
    except Exception:
        print(f"    !! {sp} is not valid JSON; not touching it. Merge the snippet manually.")
        sys.exit(0)
    bak = sp.with_suffix(".json.bak-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S"))
    bak.write_text(sp.read_text())
    print(f"    backup  -> {bak.name}")

hooks = data.setdefault("hooks", {})
ups = hooks.setdefault("UserPromptSubmit", [])
already = any(
    h.get("command") == cmd
    for group in ups if isinstance(group, dict)
    for h in group.get("hooks", []) if isinstance(h, dict)
)
if already:
    print("    settings-> UserPromptSubmit hook already registered, skipping")
else:
    ups.append({"hooks": [{"type": "command", "command": cmd}]})
    sp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"    settings-> registered UserPromptSubmit hook in {sp.name}")
PY

cat <<'EOF'

==> done.

Next steps:
  1. Export your judge key (zero Claude quota, ~$0 cost):
       export GOOGLE_GENAI_API_KEY="..."     # https://aistudio.google.com/apikey
     Put it in your shell profile so every Claude Code session sees it.

  2. If your main session runs at 1M context (opus[1m]), edit
       ~/.claude/model-router.json
     and set:
       "delegate_tiers": ["haiku"]
     (sonnet-pinned subagents inherit the [1m] flag and fail — see README,
      "Known limitations".) On a standard-context Opus session, leave the
      default ["haiku","sonnet"].

  3. Restart Claude Code (or start a new session) so the hook loads.

  4. Sanity check the hook in isolation:
       echo '{"prompt":"where is the auth middleware defined"}' \
         | python3 ~/.claude/hooks/quota-router/judge.py
     You should see a JSON object routing to worker-haiku. A prompt like
     "redesign the auth architecture for multi-tenant SaaS" should print
     nothing (Opus handles it directly).

  5. See how many Opus-equivalent tokens you are saving (Headroom-style):
       python3 ~/.claude/hooks/quota-router/stats.py
     Before you have a log, project from a task mix:
       python3 ~/.claude/hooks/quota-router/stats.py --project --per-day 40 --mix dev
EOF
