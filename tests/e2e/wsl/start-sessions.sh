#!/bin/bash
# Start interactive Claude sessions inside tmux, one per "<session-id>=<dir>" argument, each with a
# first prompt so a transcript exists. Answers the folder-trust prompt. Run as the test user:
#   wsl -d claude-reopen-test -e bash start-sessions.sh <uuid>=<dir> ...
# Also used on macOS (bash 3.2: no associative arrays) and in the Hyper-V VM. The sessions run on the
# test's own tmux server (tmux -L clai-e2e), so the user's tmux sessions are never touched.
set -u
tm() { tmux -L clai-e2e "$@"; }
export PATH="$HOME/.local/bin:$PATH"
CLAUDE="$(command -v claude)"
[ -n "$CLAUDE" ] || { echo "claude not installed" >&2; exit 1; }

i=0
for spec in "$@"; do
  sid="${spec%%=*}"
  dir="${spec#*=}"
  i=$((i + 1))
  mkdir -p "$dir"
  tm kill-session -t "cr$i" 2>/dev/null
  tm new-session -d -s "cr$i" -x 200 -y 50 -c "$dir" \
    "$CLAUDE --session-id $sid 'Reply with just the word OK and nothing else.'; exec bash"
done

# Wait for each session: accept the folder-trust prompt if shown (its default is "No, exit", so
# move the selection to "Yes" first), then wait for the reply.
trusted=" "
deadline=$((SECONDS + 150))
pending=$#
while [ "$pending" -gt 0 ] && [ $SECONDS -lt $deadline ]; do
  pending=0
  i=0
  for spec in "$@"; do
    i=$((i + 1))
    sid="${spec%%=*}"
    screen="$(tm capture-pane -p -t "cr$i" 2>/dev/null)"
    if [ "${trusted#* $i }" = "$trusted" ] && printf '%s' "$screen" | grep -qiE 'trust this folder|Yes, proceed'; then
      selected="$(printf '%s' "$screen" | grep -E '❯' | head -1)"
      if printf '%s' "$selected" | grep -qiE 'No|exit'; then
        tm send-keys -t "cr$i" Down
        sleep 0.5
      fi
      tm send-keys -t "cr$i" Enter
      trusted="$trusted$i "
    fi
    if ls "$HOME"/.claude/projects/*/"$sid".jsonl >/dev/null 2>&1 &&
       grep -q '"type":"assistant"' "$HOME"/.claude/projects/*/"$sid".jsonl 2>/dev/null; then
      :
    else
      pending=$((pending + 1))
    fi
  done
  sleep 2
done
for s in "$HOME"/.claude/sessions/*.json; do [ -f "$s" ] && cat "$s" && echo; done
[ "$pending" -eq 0 ] || { echo "TIMEOUT: $pending session(s) did not answer" >&2; tm capture-pane -p -t cr1 >&2; exit 2; }
echo "ALL_STARTED"
