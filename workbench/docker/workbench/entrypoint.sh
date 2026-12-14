#!/usr/bin/env bash
# Runs on every container start, before the command. Idempotent.
# The home directory is a persistent volume (logins, Claude Code and Codex
# settings), so anything baked into the image is linked into it here rather
# than copied: a rebuilt image takes effect on the next start.
set -euo pipefail

skills="$HOME/.claude/skills"
mkdir -p "$skills" "$HOME/.aris" "$HOME/.codex"

# Precedence: your mounted skills, then this repo, then K-Dense, then Edwin Hu's
# writing skills, then ARIS.
# The first source to claim a name wins; a real directory you created in
# ~/.claude/skills yourself is never touched.
# ARIS ships many skills; only those in the profile are linked (WORKBENCH_SKILL_PROFILE,
# default "empirical"; "all" links every ARIS skill).
profile="${WORKBENCH_SKILL_PROFILE:-empirical}"
declare -A keep
if [ "$profile" != all ]; then
  list="/opt/rka-aris-bridge/templates/skill-profiles/$profile.txt"
  [ -f "$list" ] || { echo "workbench: skill profile '$profile' not found; linking every ARIS skill" >&2; profile=all; }
  [ "$profile" = all ] || while read -r n _; do case "$n" in ''|'#'*) ;; *) keep[$n]=1;; esac; done < "$list"
fi
declare -A owner
for dir in /opt/local-skills/* /opt/rka-aris-bridge/skills/* /opt/skills/kdense/* /opt/edwinhu-writing/skills/* /opt/aris/skills/*; do
  name="$(basename "$dir")"
  [ -f "$dir/SKILL.md" ] || continue
  case "$dir" in /opt/aris/skills/*) [ "$profile" = all ] || [ -n "${keep[$name]:-}" ] || continue;; esac
  if [ -n "${owner[$name]:-}" ]; then
    echo "workbench: skill '$name' in $dir shadowed by ${owner[$name]}" >&2; continue
  fi
  owner[$name]="$dir"
  if [ -e "$skills/$name" ] && [ ! -L "$skills/$name" ]; then
    echo "workbench: ~/.claude/skills/$name is your own directory; left as is" >&2; continue
  fi
  ln -sfn "$dir" "$skills/$name"
done
# ARIS skills cite ../shared-references/*.md from their own folder; it must sit beside them.
ln -sfn /opt/aris/skills/shared-references "$skills/shared-references"

# Drop links whose target is gone, and ARIS links the profile no longer includes.
find "$skills" -maxdepth 1 -type l ! -exec test -e {} \; -delete
for link in "$skills"/*; do
  [ -L "$link" ] || continue
  case "$(readlink "$link")" in /opt/aris/skills/shared-references) ;;
    /opt/aris/skills/*) [ "${owner[$(basename "$link")]:-}" = "$(readlink "$link")" ] || rm -f "$link";; esac
done

echo /opt/aris > "$HOME/.aris/repo"                       # ARIS helper resolution (Layer 3)
rm -f "$HOME/.local/share/rka-writing-refs/edwinhu-workflows"   # older images linked the whole repo

# Codex: gpt-6.2/6.3-astra need codex-cli >= 0.177 (older clients get "not supported with a
# ChatGPT account"). Default reviewer model and the deepest reasoning tier:

[ -f "$HOME/.codex/config.toml" ] || printf 'model = "gpt-6.3-astra"\nmodel_reasoning_effort = "max"\n' > "$HOME/.codex/config.toml"

# MCP servers for Claude Code: RKA (this compose's RKA) and ARIS's Codex reviewer.
has_mcp() { python3 - "$1" <<'PY'
import json, os, sys
try:
    cfg = json.load(open(os.path.expanduser("~/.claude.json")))
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if sys.argv[1] in (cfg.get("mcpServers") or {}) else 1)
PY
}
# A home volume from before the gate registered rka with the old direct address; re-register.
rka_url_is() { python3 - "$1" <<'PY'
import json, os, sys
try:
    env = json.load(open(os.path.expanduser("~/.claude.json")))["mcpServers"]["rka"].get("env") or {}
except (OSError, ValueError, KeyError):
    sys.exit(1)
sys.exit(0 if env.get("RKA_API_URL") == sys.argv[1] else 1)
PY
}
if has_mcp rka && ! rka_url_is "$RKA_API_URL"; then claude mcp remove rka -s user >/dev/null; fi
has_mcp rka   || claude mcp add rka -s user -e "RKA_API_URL=${RKA_API_URL}" -- /app/.venv/bin/rka mcp >/dev/null
has_mcp codex || claude mcp add codex -s user -- python3 /opt/aris/mcp-servers/codex-exec/server.py >/dev/null
# Gateway Tools (WRDS status and approved exports, FRED, papers, library links):
# optional. Installed from the marketplace named by GATEWAY_MARKETPLACE_URL, once per
# home volume; it is the only path to WRDS. Update: `bin/workbench gateway-update`.
if [ -z "${GATEWAY_MARKETPLACE_URL:-}" ]; then
  echo "workbench: GATEWAY_MARKETPLACE_URL is not set; Gateway Tools (WRDS and gateway tools) not installed" >&2
else
  if has_mcp personal-gateway; then   # a hand-made registration; the plugin replaces it
    claude mcp remove personal-gateway -s user >/dev/null
  fi
  if ! claude plugin list 2>/dev/null | grep -q 'gateway-tools@home-gateway'; then
    { claude plugin marketplace add "$GATEWAY_MARKETPLACE_URL" && claude plugin install gateway-tools@home-gateway; } >/dev/null 2>&1 \
      || echo "workbench: Gateway Tools not installed (is the marketplace reachable?); WRDS and gateway tools unavailable" >&2
  fi
fi

exec "$@"
