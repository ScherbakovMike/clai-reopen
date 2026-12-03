#!/bin/bash
# Start one interactive Codex and one interactive Antigravity session in tmux (in the given folders),
# answer their folder-trust prompts, wait for the first reply, and print the session ids:
#   CODEX_ID=<uuid>  AGY_ID=<uuid>
# Usage (as the test user): start-agent-sessions.sh <codex-dir> <agy-dir>
# The sessions run on the test's own tmux server (tmux -L clai-e2e), like start-sessions.sh.
set -u
tm() { tmux -L clai-e2e "$@"; }
export PATH="$HOME/.local/bin:$PATH"
CX_DIR="$1"; AG_DIR="$2"
PROMPT='Reply with just the word OK and nothing else.'
mkdir -p "$CX_DIR" "$AG_DIR"
before_cx=$(ls ~/.codex/sessions/*/*/*/*.jsonl 2>/dev/null | sort)
before_ag=$(ls ~/.gemini/antigravity-cli/presence/*.lock 2>/dev/null | sort)
tm kill-session -t cx 2>/dev/null; tm kill-session -t ag 2>/dev/null
tm new-session -d -s cx -x 180 -y 50 -c "$CX_DIR" "codex '$PROMPT'; exec bash"
tm new-session -d -s ag -x 180 -y 50 -c "$AG_DIR" "agy -i '$PROMPT'; exec bash"

cx_trust=""; ag_trust=""; CX_ID=""; AG_ID=""
deadline=$((SECONDS + 180))
while [ $SECONDS -lt $deadline ]; do
  s1="$(tm capture-pane -p -t cx 2>/dev/null)"; s2="$(tm capture-pane -p -t ag 2>/dev/null)"
  if [ -z "$cx_trust" ] && printf '%s' "$s1" | grep -qiE 'Trust this folder|Do you trust'; then
    tm send-keys -t cx Enter; cx_trust=1
  fi
  if [ -z "$ag_trust" ] && printf '%s' "$s2" | grep -qiE 'trust the contents|trust this folder'; then
    tm send-keys -t ag Enter; ag_trust=1
  fi
  if [ -z "$CX_ID" ]; then
    f=$(comm -13 <(printf '%s\n' "$before_cx") <(ls ~/.codex/sessions/*/*/*/*.jsonl 2>/dev/null | sort) | head -1)
    [ -n "$f" ] && CX_ID=$(basename "$f" .jsonl | grep -oE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
  fi
  if [ -z "$AG_ID" ]; then
    f=$(comm -13 <(printf '%s\n' "$before_ag") <(ls ~/.gemini/antigravity-cli/presence/*.lock 2>/dev/null | sort) | head -1)
    [ -n "$f" ] && AG_ID=$(basename "$f" .lock)
  fi
  cx_ok=""; ag_ok=""
  [ -n "$CX_ID" ] && grep -q '"role":"assistant"' ~/.codex/sessions/*/*/*/*"$CX_ID".jsonl 2>/dev/null && cx_ok=1
  [ -n "$AG_ID" ] && python3 - "$AG_ID" <<'EOF' && ag_ok=1
import os, sqlite3, sys
db = os.path.expanduser("~/.gemini/antigravity-cli/conversation_summaries.db")
row = sqlite3.connect(f"file:{db}?mode=ro", uri=True).execute(
    "select step_count from conversation_summaries where conversation_id=?", (sys.argv[1],)).fetchone()
sys.exit(0 if row and row[0] >= 2 else 1)
EOF
  [ -n "$cx_ok" ] && [ -n "$ag_ok" ] && break
  sleep 2
done
echo "CODEX_ID=$CX_ID"
echo "AGY_ID=$AG_ID"
[ -n "${cx_ok:-}" ] && [ -n "${ag_ok:-}" ] && echo AGENTS_STARTED || { tm capture-pane -p -t cx | tail -15 >&2; tm capture-pane -p -t ag | tail -15 >&2; }
