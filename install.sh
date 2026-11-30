#!/usr/bin/env bash
# Install the long-task-handoff scripts into an OpenClaw workspace and
# generate a ready-to-register worker cron definition.
#
# Usage:
#   ./install.sh [TARGET_SCRIPTS_DIR] [--channel qqbot] [--to qqbot:c2c:<id>]
#
# Default TARGET_SCRIPTS_DIR = $HOME/.openclaw/workspace/scripts
# Existing files are backed up as <name>.bak.<epoch> before overwrite.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"

target="$HOME/.openclaw/workspace/scripts"
channel="${CHANNEL:-qqbot}"
to="${TO:-<chat-target>}"

while [ $# -gt 0 ]; do
  case "$1" in
    --channel) channel="$2"; shift 2 ;;
    --to)      to="$2"; shift 2 ;;
    -*) echo "unknown flag: $1" >&2; exit 2 ;;
    *)  target="$1"; shift ;;
  esac
done

mkdir -p "$target"
for f in "$here"/scripts/*.py; do
  base="$(basename "$f")"
  if [ -f "$target/$base" ] && ! cmp -s "$f" "$target/$base"; then
    cp "$target/$base" "$target/$base.bak.$(date +%s)"
    echo "backup  $base -> $base.bak.$(date +%s)"
  fi
  cp "$f" "$target/$base"
  chmod +x "$target/$base"
  echo "install $target/$base"
done

cron_json="$here/worker-cron.json"
cat > "$cron_json" <<JSON
{
  "name": "jobq-worker",
  "schedule": { "kind": "cron", "expr": "*/5 8-23 * * *", "tz": "Asia/Hong_Kong" },
  "sessionTarget": "isolated",
  "payload": {
    "kind": "agentTurn",
    "model": "<cheap-fast-model>",
    "lightContext": true,
    "timeoutSeconds": 900,
    "message": "You are a background job worker in an isolated session. Your session is isolated and EVERY sentence you emit is pushed to the user's phone. Emit nothing before your first tool call.\n\n1) python3 $target/jobq.py reap || true\n2) python3 $target/jobq.py next --worker cron || true\n3) If the output is only NO_JOB, reply exactly: NO_REPLY\n4) Otherwise read id/DIR/OUT/MAXMIN and the TASK body, do the work, write artifacts into OUT (mkdir -p OUT || true).\n5) python3 $target/jobq.py complete <id> --result \"<one line>\" || true   (or fail <id> --error \"...\")\n6) Reply with exactly one line: \"Job done: <title> - <conclusion>. Say go and I will send the details.\" Never emit MEDIA lines; proactive delivery cannot attach files."
  },
  "delivery": { "mode": "announce", "channel": "$channel", "to": "$to" },
  "failureAlert": { "mode": "announce", "channel": "$channel", "to": "$to", "after": 2, "cooldownMs": 1800000 }
}
JSON

echo
echo "scripts installed to: $target"
echo "worker cron definition written to: $cron_json"
echo "register it with your gateway's cron tool / CLI, filling <cheap-fast-model> and the chat target."
