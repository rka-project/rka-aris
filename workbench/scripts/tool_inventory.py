"""Print the workbench's tool inventory as Markdown, from inside the container.

Run:  bin/workbench run python3 /opt/rka-aris-bridge/scripts/tool_inventory.py > tools-inventory.md
(or pipe this file in on stdin when the image predates it).

Facts only: versions, MCP servers and the tools each exposes, skills, plugins,
CLI commands, Python packages. Never prints credential values; for
credentials it prints whether each allowlisted name is set.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

HOME = Path.home()


def sh(cmd: str, timeout: int = 60) -> str:
    try:
        r = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True, timeout=timeout)
        return (r.stdout or r.stderr).strip()
    except subprocess.TimeoutExpired:
        return "(timed out)"


def first_line(text: str) -> str:
    return text.splitlines()[0].strip() if text else "(not found)"


def mcp_tools(command: list[str], env: dict | None = None, wait: float = 20) -> list[dict]:
    """tools/list over stdio; returns [] if the server does not answer."""
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "tool-inventory", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    try:
        p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, env={**os.environ, **(env or {})})
    except OSError:
        return []
    for m in msgs:
        p.stdin.write(json.dumps(m) + "\n")
    p.stdin.flush()
    tools, deadline = [], time.time() + wait
    while time.time() < deadline:
        line = p.stdout.readline()
        if not line:
            break
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("id") == 2:
            tools = m.get("result", {}).get("tools", [])
            break
    p.kill()
    return tools


def mcp_call(command: list[str], tool: str, args: dict, env: dict | None = None, wait: float = 40) -> dict:
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "tool-inventory", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": args}},
    ]
    try:
        p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, env={**os.environ, **(env or {})})
    except OSError:
        return {}
    for m in msgs:
        p.stdin.write(json.dumps(m) + "\n")
    p.stdin.flush()
    deadline = time.time() + wait
    try:
        while time.time() < deadline:
            line = p.stdout.readline()
            if not line:
                break
            m = json.loads(line)
            if m.get("id") == 2:
                return json.loads(m["result"]["content"][0]["text"])
    except (ValueError, KeyError, IndexError):
        return {}
    finally:
        p.kill()
    return {}


def skill_desc(path: Path) -> str:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return ""
    m = re.search(r"^description:\s*(.+?)(?=^\w[\w-]*:|^---)", text, re.S | re.M)
    d = re.sub(r"\s+", " ", m.group(1)).strip().strip("\"'>|") if m else ""
    return (d[:157] + "…") if len(d) > 160 else d


def main() -> None:
    out = []
    w = out.append
    w("# Workbench tool inventory (generated)\n")
    w(f"Generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} inside the workbench container "
      f"by `scripts/tool_inventory.py`. Do not edit by hand; regenerate.\n")

    w("## Runtimes and CLIs\n")
    w("| Tool | Version |\n|---|---|")
    for name, cmd in [
        ("Claude Code", "claude --version"), ("Codex CLI", "codex --version"),
        ("Node.js", "node --version"), ("Python (system)", "python3 --version"),
        ("Python (research venv)", "/opt/research/.venv/bin/python --version"),
        ("RKA (app venv)", "/app/.venv/bin/rka --version 2>/dev/null || /app/.venv/bin/pip show rka 2>/dev/null | grep ^Version"),
        ("git", "git --version"), ("pdflatex", "pdflatex --version"), ("latexmk", "latexmk --version"),
        ("xelatex", "xelatex --version"), ("biber", "biber --version"), ("pdftotext (poppler)", "pdftotext -v 2>&1"),
        ("tesseract", "tesseract --version 2>&1"), ("pandoc", "pandoc --version"), ("curl", "curl --version"),
        ("jq", "jq --version"), ("sqlite3", "sqlite3 --version"),
    ]:
        exe = cmd.split()[0]
        if not exe.startswith("/") and shutil.which(exe) is None:
            w(f"| {name} | not installed |")
        else:
            w(f"| {name} | {first_line(sh(cmd))[:90]} |")
    w("")

    w("## Workbench commands\n")
    for exe in ["rka-aris", "rka-aris-hook", "workbench-init"]:
        path = shutil.which(exe)
        w(f"- `{exe}`: {path or 'not found'}")
    w("\n```text\n" + sh("rka-aris --help 2>&1 | head -40") + "\n```\n")
    w("```text\n" + sh("rka-aris lit --help 2>&1 | head -30") + "\n```\n")

    w("## MCP servers registered for Claude Code\n")
    w("```text\n" + sh("claude mcp list 2>&1", timeout=120) + "\n```\n")

    w("## Claude Code plugins\n")
    w("```text\n" + sh("claude plugin list 2>&1") + "\n```\n")

    w("## Tools each MCP server exposes\n")
    servers = []
    try:
        cfg = json.load(open(HOME / ".claude.json"))
        for name, s in (cfg.get("mcpServers") or {}).items():
            if s.get("command"):
                servers.append((name, [s["command"], *s.get("args", [])], s.get("env") or {}))
    except (OSError, ValueError):
        pass
    for bridge in sorted(glob.glob(str(HOME / ".claude/plugins/cache/home-gateway/gateway-tools/*/bridge.cjs")))[-1:]:
        servers.append(("plugin:gateway-tools:personal-gateway", ["node", bridge], {}))
    for name, cmd, env in servers:
        tools = mcp_tools(cmd, env)
        w(f"### {name}\n")
        if not tools:
            w("(no answer to tools/list)\n")
            continue
        w("| Tool | Description |\n|---|---|")
        for t in tools:
            d = re.sub(r"\s+", " ", t.get("description", "")).strip()
            w(f"| `{t['name']}` | {d[:200] + ('…' if len(d) > 200 else '')} |")
        w("")

    w("### RKA operations (rka_query / rka_execute)\n")
    idx = mcp_call(["/app/.venv/bin/rka", "mcp"], "rka_describe", {"operation": "", "include_preview": True},
                   {"RKA_API_URL": os.environ.get("RKA_API_URL", "http://rka:9712")})
    if not idx:
        w("(no answer; use `rka_describe('')`)\n")
    else:
        deprecated = set(idx.get("deprecated_operations") or [])
        for verb in ("rka_query", "rka_execute"):
            ops = [o.strip() for o in str(idx.get(verb, "")).split(",") if o.strip()]
            live = [o for o in ops if o not in deprecated]
            w(f"- `{verb}`: {len(ops)} operations, {len(ops) - len(live)} of them deprecated (frozen Writer/planning branches).")
            w("  " + ", ".join(f"`{o}`" for o in live))
        w("")

    w("## Skills linked into ~/.claude/skills\n")
    skills = sorted(p for p in (HOME / ".claude/skills").iterdir() if (p / "SKILL.md").exists())
    by_src: dict[str, list[Path]] = {}
    for p in skills:
        target = os.path.realpath(p)
        src = ("local (PI)" if target.startswith("/opt/local-skills") else
               "rka-aris-bridge" if target.startswith("/opt/rka-aris-bridge") else
               "K-Dense" if target.startswith("/opt/skills/kdense") else
               "Edwin Hu (writing)" if target.startswith("/opt/edwinhu-writing") else
               "ARIS" if target.startswith("/opt/aris") else target)
        by_src.setdefault(src, []).append(p)
    w(f"{len(skills)} skills.\n")
    for src, items in by_src.items():
        w(f"### {src} ({len(items)})\n")
        w("| Skill | Description |\n|---|---|")
        for p in items:
            w(f"| `{p.name}` | {skill_desc(p / 'SKILL.md').replace('|', '/')} |")
        w("")
    plug_skills = sorted(glob.glob(str(HOME / ".claude/plugins/cache/*/*/*/skills/*/SKILL.md")))
    if plug_skills:
        w("### From installed plugins\n")
        w("| Skill | Plugin | Description |\n|---|---|---|")
        for f in plug_skills:
            parts = Path(f).parts
            w(f"| `{parts[-2]}` | {parts[-5]}/{parts[-4]} | {skill_desc(Path(f)).replace('|', '/')} |")
        w("")

    synced = sorted(d for d in glob.glob(str(HOME / ".claude/plugins/synced/*/*")) if os.path.isdir(d))
    if synced:
        w("### Synced from the PI's claude.ai account (not configured by the workbench)\n")
        w("| Plugin | Skills | MCP servers | Skill names |\n|---|---|---|---|")
        for d in synced:
            sk = sorted(os.path.basename(os.path.dirname(f)) for f in glob.glob(d + "/skills/*/SKILL.md"))
            w(f"| {os.path.basename(d)} | {len(sk)} | {'yes' if os.path.exists(d + '/.mcp.json') else 'no'} | {', '.join(sk)} |")
        w("")

    w("## Managed policy\n")
    w("- `/etc/claude-code/managed-settings.json` hooks: " + sh(
        "python3 -c \"import json;d=json.load(open('/etc/claude-code/managed-settings.json'));"
        "print('; '.join(m['matcher']+' -> '+', '.join(h['command'] for h in m['hooks']) for m in d.get('hooks',{}).get('PreToolUse',[])))\""))
    w("- `/etc/claude-code/CLAUDE.md` sections: " + sh("grep '^## ' /etc/claude-code/CLAUDE.md | sed 's/^## //' | paste -sd ';' -") + "\n")

    w("## Credentials passed into the container (names only)\n")
    names = ["SEC_EDGAR_USER_AGENT", "SEMANTIC_SCHOLAR_API_KEY", "ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID",
             "ZOTERO_LIBRARY_TYPE", "CORE_API_KEY", "FRED_API_KEY", "ANTHROPIC_API_KEY",
             "WRDS_USERNAME", "WRDS_PASSWORD", "OPENAI_API_KEY", "GITHUB_PAT"]
    w("| Name | In this container |\n|---|---|")
    for n in names:
        w(f"| `{n}` | {'set' if os.environ.get(n) else 'absent'} |")
    w("")

    w("## Research Python environment (/opt/research/.venv)\n")
    w("```text\n" + sh("/opt/research/.venv/bin/pip list --format=freeze 2>/dev/null") + "\n```\n")

    w("## Mounted folders\n")
    w("```text\n" + sh("findmnt -rn -o TARGET,SOURCE,OPTIONS | grep -E '^/(work|opt/local-skills|home/researcher/WRDS)' | awk '{print $1, ($3 ~ /(^|,)ro(,|$)/ ? \"ro\" : \"rw\")}'") + "\n```")
    print("\n".join(out))


if __name__ == "__main__":
    main()
