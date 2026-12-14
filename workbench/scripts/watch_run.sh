#!/usr/bin/env bash
# Watch one headless workbench run and exit as soon as it needs attention.
# Usage: scripts/watch_run.sh <container> <raw-output-file> [idle-minutes]
# Exit reasons (printed): finished, usage-limit, idle (session silent with no
# Codex job running), long-wait (a shell loop sleeping for over 20 minutes).
set -u
c=$1 raw=$2 idle_max=${3:-15}
while :; do
  if ! docker ps -q --filter "name=^${c}$" | grep -q .; then echo "finished: container $c exited"; exit 0; fi
  if grep -q "hit your .*limit" "$raw" 2>/dev/null; then echo "usage-limit: $(grep -o 'hit your .*' "$raw" | tail -1)"; exit 0; fi
  state=$(docker exec "$c" bash -c '
    f=$(ls -t ~/.claude/projects/*/*.jsonl 2>/dev/null | head -1)
    idle=$(( ( $(date +%s) - $(stat -c %Y "$f") ) / 60 ))
    codex=$(ps -eo args | grep -c "^/.*codex exec")
    # only shells count: the agent process itself carries the whole brief, which
    # may quote a wait loop (a first version of this script matched it)
    longwait=$(ps -eo etimes=,comm=,args= | awk "\$1>1200 && (\$2==\"bash\" || \$2==\"sh\") && /do sleep/" | wc -l)
    echo "$idle $codex $longwait"' 2>/dev/null) || { sleep 60; continue; }
  read -r idle codex longwait <<<"$state"
  if [ "${longwait:-0}" -gt 0 ]; then echo "long-wait: a shell wait loop has run over 20 minutes (codex jobs: $codex)"; exit 0; fi
  if [ "${idle:-0}" -ge "$idle_max" ] && [ "${codex:-0}" -eq 0 ]; then echo "idle: session silent ${idle} min, no Codex job running"; exit 0; fi
  sleep 60
done
