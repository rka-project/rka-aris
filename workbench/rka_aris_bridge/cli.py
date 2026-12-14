"""rka-aris: sync an ARIS project into one RKA project.

  python -m rka_aris_bridge init --project-id prj_... [--api-url URL]
  python -m rka_aris_bridge sync [--wiki-only]
  python -m rka_aris_bridge status
  python -m rka_aris_bridge install-shim

Run from the ARIS project root (or pass --root). Config: .aris/rka.json.
Ledger: .aris/rka-ledger.json.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from .client import RkaClient, RkaError
from .ledger import Ledger
from .sync import Sync

CONFIG = ".aris/rka.json"
LEDGER = ".aris/rka-ledger.json"
SHIM = Path(__file__).resolve().parent.parent / "shim" / "research_wiki.py"


def _load_config(root: Path) -> dict:
    path = root / CONFIG
    if not path.exists():
        sys.exit(f"rka-aris: {path} missing; run `python -m rka_aris_bridge init --project-id prj_...` first")
    cfg = json.loads(path.read_text())
    # The environment names the way to RKA (in the workbench: the gate); a project bound
    # before the gate existed still has the old direct address in its rka.json.
    cfg["api_url"] = os.environ.get("RKA_API_URL") or cfg["api_url"]
    return cfg


def cmd_init(root: Path, args) -> None:
    client = RkaClient(args.api_url, args.project_id)
    version = client.check_contract()
    path = root / CONFIG
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"api_url": args.api_url, "project_id": args.project_id,
                                "wiki": "research-wiki"}, indent=2))
    print(f"rka-aris: bound {root} to {args.project_id} on RKA {version} ({path})")


def cmd_sync(root: Path, args) -> None:
    cfg = _load_config(root)
    client = RkaClient(cfg["api_url"], cfg["project_id"])
    client.check_contract()
    with Ledger.open(root / LEDGER, cfg["project_id"]) as ledger:
        counts = Sync(client, ledger, root, cfg.get("writing_mission"), cfg.get("audit_targets")).run(
            root / cfg.get("wiki", "research-wiki"), audits=not args.wiki_only)
    print("rka-aris sync: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to do"))


def cmd_status(root: Path, args) -> None:
    cfg = _load_config(root)
    ledger = Ledger(root / LEDGER, cfg["project_id"])
    recs = ledger.data["records"].values()
    done = Counter(r["kind"] for r in recs if r["done"])
    pending = Counter(r["kind"] for r in recs if not r["done"])
    print(f"project {cfg['project_id']} @ {cfg['api_url']}")
    print("synced:  " + (", ".join(f"{k}={v}" for k, v in sorted(done.items())) or "none"))
    if pending:
        print("unfinished (rerun sync): " + ", ".join(f"{k}={v}" for k, v in sorted(pending.items())))


def cmd_install_shim(root: Path, args) -> None:
    """Put the shim where ARIS looks first (.aris/tools/research_wiki.py) and keep
    ARIS's own helper beside it as research_wiki.aris.py for the shim to call."""
    tools = root / ".aris" / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    target, original = tools / "research_wiki.py", tools / "research_wiki.aris.py"
    if target.is_symlink() and target.resolve() == SHIM:
        print(f"rka-aris: shim already installed at {target}")
        return
    if target.exists() or target.is_symlink():
        if original.exists() or original.is_symlink():
            sys.exit(f"rka-aris: both {target} and {original} exist; resolve by hand")
        os.replace(target, original)
    target.symlink_to(SHIM)
    print(f"rka-aris: {target} -> {SHIM}" + (f" (ARIS helper kept at {original})" if original.exists() else ""))


def _refused(exc: RkaError) -> str:
    """The gate's refusal as the agent should read it: the rule, why, and what to do."""
    body = exc.json()
    if body.get("error") == "refused_by_gate":
        return f"refused by the gate ({body.get('rule')}): {body.get('message')}" + \
            (f"\n  instead: {body['instead']}" if body.get("instead") else "")
    return str(exc)


def cmd_lit(root: Path, args) -> None:
    """Full-text rule, kept by the gate: status | fetch | request | audit."""
    from . import literature as lit
    cfg = _load_config(root)
    client = RkaClient(cfg["api_url"], cfg["project_id"])
    mission = args.mission or cfg.get("mission") or cfg.get("writing_mission")
    try:
        if args.action == "status":
            for lit_id in args.lit_ids:
                print(lit.status(client, lit_id).line())
        elif args.action == "fetch":
            if args.file and not mission:
                sys.exit("rka-aris lit fetch --file: pass --mission mis_... (the PI's confirmation is a checkpoint, "
                         "and checkpoints belong to a mission)")
            for lit_id in args.lit_ids:
                out = lit.register(client, lit_id, args.file, mission)
                s = lit.Standing.from_dict(out["standing"])
                print(f"{out['how']}\n{s.line()}")
                if out.get("registered"):
                    print(f"  text extracted by the gate: {lit.save_text(client, lit_id)} (quote from this copy)")
                if s.state == lit.State.UNCONFIRMED:
                    print("  -> the file waits for the PI to confirm that it is the paper. Do not wait: cite the paper "
                          "for existence only, rest no decision or claim on it, and carry on.")
                elif s.state in (lit.State.NO_FULLTEXT, lit.State.REQUESTED):
                    print(f"  -> not found. Raise it: rka-aris lit request {lit_id} --why \"...\"")
        elif args.action == "request":
            if not mission:
                sys.exit("rka-aris lit request: pass --mission mis_... (checkpoints belong to a mission)")
            for lit_id in args.lit_ids:
                print(f"{lit_id}: raised to the PI as {lit.request(client, lit_id, mission, args.why)['checkpoint']}. "
                      "Do not wait: cite the paper for existence only, rest no decision or claim on it, and carry on "
                      "with everything else.")
        elif args.action == "audit":
            found = lit.audit(client)
            for h in found["held"]:
                print(f"{h['kind']} {h['id']} ({h['label']}): {h['line']}")
            print(f"rka-aris lit audit: {found['count']} dependency(ies) on unread literature")
            if found["count"]:
                sys.exit(1)
    except RkaError as exc:
        sys.exit(f"rka-aris lit {args.action}: {_refused(exc)}")


def cmd_queue(root: Path, args) -> None:
    """PI decision queue, kept by the gate: add | status | review. See queue.py."""
    from . import queue
    cfg = _load_config(root)
    client = RkaClient(cfg["api_url"], cfg["project_id"])
    try:
        if args.action == "add":
            mission = args.mission or cfg.get("mission") or cfg.get("writing_mission")
            if not mission:
                sys.exit("rka-aris queue add: pass --mission mis_... (checkpoints belong to a mission)")
            if not (args.question and args.recommend and args.why):
                sys.exit("rka-aris queue add: --question, --option (twice or more), --recommend and --why are required")
            try:
                options = [queue.parse_option(o) for o in args.option or []]
                queue.check_options(options, args.recommend)
            except ValueError as exc:
                sys.exit(f"rka-aris queue add: {exc}")
            out = queue.add(client, mission_id=mission, question=args.question, options=options,
                            recommended=args.recommend, why=args.why, phase=args.phase, claims=args.claim,
                            journal=args.journal, literature=args.literature, parks=args.parks)
            print(f"queued for the PI as {out['checkpoint']}; provisional decision {out['decision']} takes option "
                  f"{args.recommend}.\nCarry on with that option. Do not wait. State in the report that it is provisional.")
        elif args.action == "status":
            state = queue.status(client)
            for e in state["entries"]:
                print(f"{e['checkpoint']} [{e['verdict']}] took {e['recommended']}: {e['question'][:90]}")
            for d in state["rework"]:
                print(f"{d['id']} [overruled, rework open] {(d.get('question') or '')[:90]}")
        elif args.action == "review":
            done = queue.review(client)
            if args.json:
                print(json.dumps(done["answered"], indent=2, ensure_ascii=False))
            for r in ([] if args.json else done["answered"]):
                print(f"{r['checkpoint']} {r['verdict'].upper()}: {r['question']}\n  PI: {r['pi_answer']}")
                if r["verdict"] == "overruled":
                    print(f"  your provisional choice was: {r.get('provisional_choice')}\n"
                          f"  redo what rested on it (claims: {', '.join(r.get('claims') or []) or 'none listed'}), "
                          f"then\n  supersede {r['decision']} with a decision that follows the PI's ruling and cites "
                          f"{r['checkpoint']}.")
            if not args.json:
                print(f"rka-aris queue review: {len(done['answered'])} newly answered; {len(done['rework'])} overruled "
                      "decision(s) still to rework")
            if done["rework"]:
                sys.exit(1)
    except RkaError as exc:
        sys.exit(f"rka-aris queue {args.action}: {_refused(exc)}")


def cmd_digest(root: Path, args) -> None:
    from . import queue
    from .client import items
    cfg = _load_config(root)
    client = RkaClient(cfg["api_url"], cfg["project_id"])
    try:
        text = queue.digest(queue.status(client), items(client.get("/api/checkpoints", status="open", limit=200)),
                            cfg.get("web_url"))
    except RkaError as exc:
        sys.exit(f"rka-aris digest: {_refused(exc)}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"rka-aris digest: wrote {args.out}")
    else:
        print(text)


def cmd_round(root: Path, args) -> None:
    from . import runner
    if args.action == "status":
        manifest, text = runner.status_line(root)
        print(json.dumps(manifest, ensure_ascii=False) if args.json else text)
        return
    if not args.name:
        sys.exit("rka-aris round run: name the round (the directory under .aris/rounds)")
    try:
        sys.exit(runner.run_round(root, args.name, new=args.new))
    except runner.RoundError as exc:
        print(f"rka-aris round: {exc}", file=sys.stderr)
        sys.exit(runner.EXIT["locked"] if "holds this project" in str(exc) else 2)


def cmd_job(root: Path, args) -> None:
    from . import jobs
    if args.action == "run":
        sys.exit(jobs.run(root, args.id or "", args.argv, args.timeout or 3600, args.expect_no_changes))
    if args.action == "wait":
        if not args.argv:
            sys.exit("rka-aris job wait: name the job")
        sys.exit(jobs.wait(root, args.argv[0], args.timeout or 540))
    for row in jobs.listing(root):
        print(json.dumps(row))


def cmd_check(root: Path, args) -> None:
    from . import checks
    if args.what == "scan":
        if not (args.path and args.venue and args.paper_type):
            sys.exit("rka-aris check scan: pass MANUSCRIPT --venue V --paper-type T")
        problems = checks.scan(root, args.path, args.venue, args.paper_type)
    elif args.what == "audit":
        if not (args.findings and len(args.findings) == 1 and args.responses):
            sys.exit("rka-aris check audit: pass one --findings AUDIT.json and --responses FILE")
        problems, graded = checks.audit(root, root / args.findings[0], root / args.responses)
        print(f"graded: {graded['items']} items; blocking {graded['block']}, to handle {graded['handle']}, "
              f"recorded {graded['record']}{'; STALE' if graded['stale'] else ''}")
    elif args.what == "dispositions":
        if not args.responses:
            sys.exit("rka-aris check dispositions: pass --findings FILE... --responses FILE")
        problems = checks.dispositions([root / f for f in args.findings or []], root / args.responses)
    else:
        if not args.path:
            sys.exit(f"rka-aris check {args.what}: pass the plans directory")
        cfg = _load_config(root)
        client = RkaClient(cfg["api_url"], cfg["project_id"])
        problems = getattr(checks, args.what)(client, root / args.path)
    for line in problems:
        print(line)
    print(f"rka-aris check {args.what}: {'ok' if not problems else str(len(problems)) + ' problem(s)'}")
    if problems:
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="rka-aris")
    p.add_argument("--root", type=Path, default=Path.cwd())
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--project-id", required=True)
    i.add_argument("--api-url", default=os.environ.get("RKA_API_URL", "http://127.0.0.1:9712"))
    s = sub.add_parser("sync")
    s.add_argument("--wiki-only", action="store_true")
    sub.add_parser("status")
    sub.add_parser("install-shim")
    lp = sub.add_parser("lit", help="full-text reading rule (kept by the RKA gate)")
    lp.add_argument("action", choices=["status", "fetch", "request", "audit"])
    lp.add_argument("lit_ids", nargs="*")
    lp.add_argument("--file", type=Path, help="fetch: a full-text PDF or text file you already have; its bytes go to the gate (the PI must confirm it is the paper)")
    lp.add_argument("--mission", help="request, fetch: mission a checkpoint to the PI belongs to")
    lp.add_argument("--why", default="it bears on a decision or claim", help="request: what the paper decides")
    q = sub.add_parser("queue", help="PI decision queue (non-blocking)")
    q.add_argument("action", choices=["add", "status", "review"])
    q.add_argument("--question")
    q.add_argument("--option", action="append", help="'LABEL::description::gains and costs'; give at least two")
    q.add_argument("--recommend", help="label of the option you take")
    q.add_argument("--why", help="why that option, in one or two sentences")
    q.add_argument("--phase", default="execution")
    q.add_argument("--mission")
    q.add_argument("--claim", action="append", help="claim id resting on this decision (repeatable)")
    q.add_argument("--journal", action="append", help="journal id justifying it (repeatable)")
    q.add_argument("--literature", action="append", help="literature id it rests on (repeatable)")
    q.add_argument("--parks", help="what stays parked until the PI answers, if anything")
    q.add_argument("--json", action="store_true", help="review: machine-readable output")
    dg = sub.add_parser("digest", help="one page for the PI: provisional decisions and parked items")
    dg.add_argument("--out", type=Path)
    rd = sub.add_parser("round", help="run a round's steps in order, or show the latest run")
    rd.add_argument("action", choices=["run", "status"])
    rd.add_argument("name", nargs="?")
    rd.add_argument("--new", action="store_true", help="run: start a fresh run instead of continuing an unfinished one")
    rd.add_argument("--json", action="store_true")
    jb = sub.add_parser("job", help="a long command with a deadline and a receipt")
    jb.add_argument("action", choices=["run", "wait", "list"])
    jb.add_argument("--id")
    jb.add_argument("--expect-no-changes", action="store_true",
                    help="run: record the git working tree before and after (outside .aris/); exit 3 if the job changed it")
    jb.add_argument("--timeout", type=float, help="seconds: run's deadline (default 3600), wait's patience (default 540)")
    jb.add_argument("argv", nargs="*", help="wait: NAME. For run, give the command after `--`")
    ck = sub.add_parser("check", help="a step's exit condition")
    ck.add_argument("what", choices=["plans", "experiments", "dispositions", "audit", "scan"])
    ck.add_argument("path", nargs="?")
    ck.add_argument("--findings", action="append")
    ck.add_argument("--responses")
    ck.add_argument("--venue")
    ck.add_argument("--paper-type")
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if "job" in argv and "--" in argv:           # everything after `--` is the job's own command line
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1:]
    args = p.parse_args(argv)
    if args.cmd == "job" and args.action == "run":
        args.argv = command
    try:
        _dispatch(args)
    except RkaError as exc:
        sys.exit(f"rka-aris: {exc}")


def _dispatch(args) -> None:
    {"init": cmd_init, "sync": cmd_sync, "status": cmd_status,
     "install-shim": cmd_install_shim, "lit": cmd_lit, "queue": cmd_queue, "digest": cmd_digest,
     "round": cmd_round, "job": cmd_job, "check": cmd_check}[args.cmd](args.root.resolve(), args)
