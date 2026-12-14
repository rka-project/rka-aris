#!/usr/bin/env python3
"""Stand-in for `claude -p --output-format stream-json`, for the runner's tests.

Each invocation takes the next behaviour from the JSON list in $FAKE_AGENT_PLAN and
appends what it was called with to $FAKE_AGENT_LOG. Behaviours:
  {"do": "ok", "sh": "shell command run in the project"}   a normal session
  {"do": "limit", "resets_in": 2}                          stops at a usage limit
  {"do": "limit_text"}                                     a limit named only in text
  {"do": "die"}                                            exits with no result event
  {"do": "hang"}                                           starts and never ends
"""
import json
import os
import subprocess
import sys
import time

plan_path, log_path = os.environ["FAKE_AGENT_PLAN"], os.environ["FAKE_AGENT_LOG"]
args = sys.argv[1:]
resume = args[args.index("--resume") + 1] if "--resume" in args else None
prompt = sys.stdin.read()
plan = json.load(open(plan_path))
count_path = plan_path + ".n"
n = int(open(count_path).read()) if os.path.exists(count_path) else 0
open(count_path, "w").write(str(n + 1))
step = plan[n] if n < len(plan) else {"do": "ok"}
session = resume or f"sess-{n}"
with open(log_path, "a") as log:
    log.write(json.dumps({"n": n, "resume": resume, "do": step["do"], "args": args, "prompt": prompt,
                          "run_dir": os.environ.get("RKA_ARIS_RUN_DIR"),
                          "bg": os.environ.get("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS")}) + "\n")


def emit(event):
    print(json.dumps({**event, "session_id": session}), flush=True)


emit({"type": "system", "subtype": "init", "tools": [], "mcp_servers": []})
emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}})
if step["do"] == "hang":
    time.sleep(3600)
if step["do"] == "die":
    sys.exit(137)
if step["do"] == "limit":
    emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": int(time.time()) + step.get("resets_in", 2),
                                                          "rateLimitType": "seven_day"}})
    emit({"type": "result", "subtype": "error", "is_error": True, "result": "You've hit your weekly limit", "permission_denials": []})
    sys.exit(1)
if step["do"] == "limit_text":
    emit({"type": "result", "subtype": "error", "is_error": True, "result": "You've hit your weekly limit · resets soon", "permission_denials": []})
    sys.exit(1)
if step.get("sh"):
    subprocess.run(step["sh"], shell=True, check=True)
emit({"type": "result", "subtype": "success", "is_error": False, "result": "report", "num_turns": 2,
      "permission_denials": [{"tool_name": t} for t in step.get("denied", [])], "terminal_reason": "completed"})
