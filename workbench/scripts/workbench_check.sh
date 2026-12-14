#!/usr/bin/env bash
# Inside the workbench: check every tool is present and wired, then run the
# bridge end-to-end suite against this workbench's RKA, through the gate.
# The suite runs as the agent (--agent-only): nothing here can act as the PI.
# The gate's own end-to-end checks, which need the PI listener, run on the host
# (scripts/gate_integration.py).
#   bin/workbench run bash /opt/rka-aris-bridge/scripts/workbench_check.sh [--no-e2e]
set -uo pipefail
fail=0
check() {  # check <label> <command...>
  local label="$1"; shift
  if out="$("$@" 2>&1)"; then printf 'ok    %-28s %s\n' "$label" "$(echo "$out" | head -1)"
  else printf 'FAIL  %-28s %s\n' "$label" "$(echo "$out" | tail -1)"; fail=1; fi
}

check "claude code"          claude --version
check "codex"                codex --version
check "rka core"             rka --version
check "rka api (via gate)"   curl -fsS "$RKA_API_URL/api/health"
check "rka-aris bridge"      rka-aris --help
check "python stack"         python3 -c "import pandas, numpy, scipy, statsmodels, linearmodels, pingouin, matplotlib, wrds; print('statsmodels', statsmodels.__version__)"
check "latex"                sh -c "command -v latexmk && pdflatex --version | head -1"
check "aris helper"          python3 /opt/aris/tools/research_wiki.py --help
check "aris repo pointer"    cat "$HOME/.aris/repo"
check "edwin hu: writing only" sh -c "test -f /opt/edwinhu-writing/PROVENANCE.md && ! test -e /opt/refs && ls /opt/edwinhu-writing/skills | tr '\n' ' '"
check "edwin prose-audit runs" python3 /opt/edwinhu-writing/scripts/prose-audit.py --help
check "bash hook (managed)"    sh -c "test \"\$(stat -c %U /etc/claude-code/managed-settings.json)\" = root && ! test -w /etc/claude-code/managed-settings.json && grep -c rka-aris-hook /etc/claude-code/managed-settings.json"
check "gate refuses pi writes" sh -c "test \"\$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{\"content\":\"x\",\"source\":\"pi\"}' \"\$RKA_API_URL/api/notes\")\" = 403 && echo 403"
check "claude reads managed path" sh -c "b=\$(readlink -f \$(command -v claude)); grep -qa '/etc/claude-code' \$b && grep -qa 'managed-settings.json' \$b && echo 'binary reads /etc/claude-code/managed-settings.json'"
check "pdf text extraction"    sh -c "command -v pdftotext && python3 -c 'import pypdf'"
check "mcp: rka + codex"     python3 -c "import json,os; s=json.load(open(os.path.expanduser('~/.claude.json')))['mcpServers']; assert {'rka','codex'} <= set(s), s; print(sorted(s))"

for s in research-writing academic-humanizer anti-defensive-writing-en review-academic-writing \
         statistical-analysis statsmodels hypothesis-generation peer-review \
         writing-econ writing-general de-ai-revise ai-anti-patterns \
         paper-write paper-claim-audit result-to-claim research-wiki design-review positioning-review; do
  check "skill $s" test -f "$HOME/.claude/skills/$s/SKILL.md"
done
check "aris shared-references" test -f "$HOME/.claude/skills/shared-references/pi-queue.md"
check "skills linked"        sh -c "ls $HOME/.claude/skills | wc -l"
check "no allowed-tools in K-Dense" sh -c "! grep -l '^allowed-tools:' /opt/skills/kdense/*/SKILL.md"

if [ "${1:-}" != "--no-e2e" ]; then
  echo "--- bridge e2e against $RKA_API_URL (as the agent)"
  if python3 /opt/rka-aris-bridge/scripts/e2e.py --api-url "$RKA_API_URL" --aris-repo /opt/aris --agent-only | tail -2; then :; else fail=1; fi
fi
[ "$fail" = 0 ] && echo "WORKBENCH CHECK PASS" || { echo "WORKBENCH CHECK FAIL"; exit 1; }
