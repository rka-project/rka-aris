"""Check that tables and columns the proposed templates need exist in the PI's
WRDS account. Runs in the workbench: exports metadata through the gateway bridge
(schemas / tables / columns templates) and prints only whether each candidate
name exists. Export contents are never printed."""
import csv, json, subprocess, sys, time

import glob, os
# the natively installed plugin (bin/workbench installs it from the PI's marketplace)
BRIDGE = ["node", sorted(glob.glob(os.path.expanduser("~/.claude/plugins/cache/home-gateway/gateway-tools/*/bridge.cjs")))[-1]]

def export_all(calls):
    msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "template-probe", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wrds_status", "arguments": {}}}]
    for i, args in enumerate(calls, start=2):
        msgs.append({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "wrds_export", "arguments": args}})
    p = subprocess.Popen(BRIDGE, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    for m in msgs:
        p.stdin.write(json.dumps(m) + "\n"); p.stdin.flush()
    out, want = {}, set(range(1, len(calls) + 2))
    deadline = time.time() + 60 + 20 * len(calls)
    while want and time.time() < deadline:
        line = p.stdout.readline()
        if not line:
            break
        m = json.loads(line)
        if m.get("id") in want:
            want.discard(m["id"]); out[m["id"]] = m
    p.kill()
    status = json.loads(out[1]["result"]["content"][0]["text"])["text"]
    if status != "online":
        sys.exit(f"WRDS is {status}; stopping (only the PI can connect).")
    receipts = []
    for i, args in enumerate(calls, start=2):
        m = out.get(i, {})
        if "result" not in m:
            receipts.append((args, None, (m.get("error") or {}).get("message", "no reply")))
        else:
            text = m["result"]["content"][0]["text"]
            try:
                rec = json.loads(text)
            except ValueError:  # the gateway answered with a message, not a receipt
                receipts.append((args, None, text[:200])); continue
            receipts.append((args, rec, None) if "filename" in rec else (args, None, text[:200]))
    return receipts

def names(receipt, field_hint):
    with open(receipt["filename"], newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return set()
    key = next((k for k in rows[0] if field_hint in k.lower()), list(rows[0])[0])
    return {r[key].strip().lower() for r in rows}

def export_seq(calls):
    out = []
    for c in calls:
        out += export_all([c])
    return out

spec = json.load(open(sys.argv[1]))
import glob, os
latest = sorted(glob.glob(os.path.expanduser("~/WRDS-Exports/schemas-*.csv")))[-1]
have_schemas = names({"filename": latest}, "schema")
for s_ in spec.get("schema_candidates", []):
    print(f"schema {s_:<22} {'accessible' if s_ in have_schemas else 'not listed'}")
# 1) tables per schema
calls = [{"query": "tables", "schema": s} for s in spec["schemas"]]
got = export_seq(calls)
tables = {}
for args, rec, err in got:
    tables[args["schema"]] = names(rec, "table") if rec else set()
    print(f"schema {args['schema']:<14} tables={len(tables[args['schema']]):>5}" + (f"  ERROR {err}" if err else ""))
# 2) columns per needed table that exists
need = spec["columns"]
calls = [{"query": "columns", "schema": t.split(".")[0], "table": t.split(".")[1]}
         for t in need if t.split(".")[1] in tables.get(t.split(".")[0], set())]
for t in need:
    s, tb = t.split(".")
    if tb not in tables.get(s, set()):
        print(f"MISSING TABLE {t}")
got = export_seq(calls) if calls else []
for args, rec, err in got:
    t = f"{args['schema']}.{args['table']}"
    cols = names(rec, "column") if rec else set()
    want = [c.lower() for c in need[t]]
    have = [c for c in want if c in cols]
    miss = [c for c in want if c not in cols]
    print(f"{t:<34} {len(have)}/{len(want)} present" + (f"; missing: {', '.join(miss)}" if miss else "") + (f"  ERROR {err}" if err else ""))
