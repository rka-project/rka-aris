#!/usr/bin/env python3
"""Fault-injection tests of the round runner and the job wrapper. No model and no RKA.

  python3.13 scripts/test_runner.py        (Python 3.11 or later)

A stand-in agent (scripts/fake_agent.py) plays each failure: a usage limit, a session
that dies, a step that reports without meeting its exit conditions, a runner that is
killed. Each test asserts what the runner did next and what the manifest says.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from rka_aris_bridge import checks  # noqa: E402

ROUND = '''
[vars]
rka_project = "prj_test"
reviewer_model = "gpt-test"
[[step]]
id = "a"
brief = "a.md"
  [[step.check]]
  name = "a wrote its file"
  file = "{{round_dir}}/a.out"
[[step]]
id = "b"
brief = "b.md"
  [[step.check]]
  name = "b's command passes"
  run = ["test", "-s", "{{round_dir}}/b.out"]
'''


class Project:
    def __init__(self, plan):
        self.root = Path(tempfile.mkdtemp(prefix="runner-test-")).resolve()
        rd = self.root / ".aris/rounds/r1"
        rd.mkdir(parents=True)
        (rd / "round.toml").write_text(ROUND)
        (rd / "a.md").write_text("Do A for {{rka_project}}.")
        (rd / "b.md").write_text("Do B.")
        self.plan, self.log = self.root / "plan.json", self.root / "agent.log"
        self.plan.write_text(json.dumps(plan))
        self.env = {**os.environ, "PYTHONPATH": str(REPO), "RKA_ARIS_AGENT": f"{sys.executable} {REPO / 'scripts/fake_agent.py'}",
                    "FAKE_AGENT_PLAN": str(self.plan), "FAKE_AGENT_LOG": str(self.log),
                    "RKA_ARIS_LIMIT_MARGIN": "0", "RKA_ARIS_OUTSIDE_WORKBENCH": "tests-only", "RKA_ARIS_HEARTBEAT_SECONDS": "0.3", "RKA_ARIS_STALE_SECONDS": "2"}

    def cli(self, *args, **kw):
        return subprocess.run([sys.executable, "-m", "rka_aris_bridge", "--root", str(self.root), *args],
                              env=self.env, capture_output=True, text=True, **kw)

    def start(self, *args):
        return subprocess.Popen([sys.executable, "-m", "rka_aris_bridge", "--root", str(self.root), *args],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def manifest(self):
        runs = sorted((self.root / ".aris/runs").glob("*/manifest.json"))
        return json.loads(runs[-1].read_text())

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def wait_for(self, what, seconds=15):
        end = time.time() + seconds
        while time.time() < end:
            try:
                if what():
                    return
            except (OSError, ValueError, IndexError):
                pass
            time.sleep(0.1)
        raise AssertionError("timed out waiting")

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


A_OK = {"do": "ok", "sh": "echo x > .aris/rounds/r1/a.out"}
B_OK = {"do": "ok", "sh": "echo x > .aris/rounds/r1/b.out"}


class RunnerTests(unittest.TestCase):
    def project(self, plan):
        p = Project(plan)
        self.addCleanup(p.close)
        return p

    def step(self, p, sid):
        return next(s for s in p.manifest()["steps"] if s["id"] == sid)

    def test_a_round_runs_its_steps_in_order_and_ends_done(self):
        p = self.project([A_OK, B_OK])
        out = p.cli("round", "run", "r1")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        m = p.manifest()
        self.assertEqual((m["status"], [s["status"] for s in m["steps"]]), ("done", ["done", "done"]))
        first = p.calls()[0]
        self.assertIn("Do A for prj_test.", first["prompt"])
        self.assertIn("a wrote its file: `.aris/rounds/r1/a.out` exists", first["prompt"], "the agent is shown its exit conditions")
        self.assertIn("--allowedTools", first["args"])
        self.assertEqual(first["bg"], "0", "the profile's environment reaches the agent")
        self.assertTrue(first["run_dir"].endswith(m["run_id"]))
        self.assertFalse((p.root / ".aris/runs/LOCK").exists(), "the lock is released")
        self.assertIn("steps 2/2 done", p.cli("round", "status").stdout)

    def test_unmet_conditions_get_one_more_pass_in_the_same_session(self):
        p = self.project([{"do": "ok"}, A_OK, B_OK])
        self.assertEqual(p.cli("round", "run", "r1").returncode, 0)
        calls = p.calls()
        self.assertEqual([c["resume"] for c in calls], [None, "sess-0", None])
        self.assertIn("a wrote its file", calls[1]["prompt"])
        self.assertEqual([a["reason"] for a in self.step(p, "a")["attempts"]], ["first", "unmet"])

    def test_still_unmet_after_the_second_pass_stops_the_round_and_the_lead_can_continue_it(self):
        p = self.project([{"do": "ok"}, {"do": "ok"}, B_OK])
        out = p.cli("round", "run", "r1")
        self.assertEqual(out.returncode, 3, out.stdout + out.stderr)
        m = p.manifest()
        self.assertEqual((m["status"], self.step(p, "a")["status"], self.step(p, "b")["status"]), ("unmet", "unmet", "pending"))
        self.assertIn("unmet: a wrote its file", p.cli("round", "status").stdout)
        self.assertEqual(len(p.calls()), 2, "no third session")
        (p.root / ".aris/rounds/r1/a.out").write_text("fixed by the lead")
        self.assertEqual(p.cli("round", "run", "r1").returncode, 0)
        self.assertEqual(len(p.calls()), 3, "step a passes on re-check without a session; only b runs")
        self.assertEqual(len(list((p.root / ".aris/runs").glob("*/manifest.json"))), 1, "the same run is continued")

    def test_a_usage_limit_waits_for_the_reported_reset_and_resumes_the_session(self):
        p = self.project([{"do": "limit", "resets_in": 3}, A_OK, B_OK])
        started = time.time()
        proc = p.start("round", "run", "r1")
        p.wait_for(lambda: p.manifest()["status"] == "limit-wait")
        self.assertIn("usage limit (seven_day); resumes at", p.cli("round", "status").stdout)
        self.assertEqual(proc.wait(timeout=30), 0)
        self.assertGreaterEqual(time.time() - started, 2)
        calls = p.calls()
        self.assertEqual(calls[1]["resume"], "sess-0")
        self.assertIn("usage limit", calls[1]["prompt"])
        self.assertIn("reconcile", calls[1]["prompt"])
        self.assertEqual([a["outcome"] for a in self.step(p, "a")["attempts"]], ["limit", "ok"])

    def test_a_limit_with_no_reset_time_stops_instead_of_guessing(self):
        p = self.project([{"do": "limit_text"}])
        self.assertEqual(p.cli("round", "run", "r1").returncode, 4)
        self.assertEqual(p.manifest()["status"], "limit-stopped")
        self.assertEqual(len(p.calls()), 1)

    def test_a_session_that_dies_is_resumed_once(self):
        p = self.project([{"do": "die"}, A_OK, B_OK])
        self.assertEqual(p.cli("round", "run", "r1").returncode, 0)
        calls = p.calls()
        self.assertEqual(calls[1]["resume"], "sess-0")
        self.assertIn("without a final report", calls[1]["prompt"])

    def test_a_second_death_fails_the_step(self):
        p = self.project([{"do": "die"}, {"do": "die"}, A_OK])
        self.assertEqual(p.cli("round", "run", "r1").returncode, 1)
        self.assertEqual((p.manifest()["status"], self.step(p, "a")["status"], len(p.calls())), ("failed", "failed", 2))

    def test_one_round_at_a_time_and_a_killed_runner_is_continued(self):
        p = self.project([{"do": "hang"}, A_OK, B_OK])
        first = p.start("round", "run", "r1")
        p.wait_for(lambda: p.calls() and self.step(p, "a")["attempts"][0].get("session_id"))
        second = p.cli("round", "run", "r1", "--new")
        self.assertEqual(second.returncode, 5, second.stdout + second.stderr)
        self.assertIn("One round runs at a time", second.stderr)
        same = p.cli("round", "run", "r1")
        self.assertEqual(same.returncode, 5, "continuing the live run from a second runner is refused too")
        self.assertEqual(len(p.calls()), 1)
        agent_pid = self.step(p, "a")["attempts"][0]["pid"]
        first.send_signal(signal.SIGKILL)
        first.wait()
        os.kill(agent_pid, signal.SIGKILL)               # a killed container takes the agent with it
        time.sleep(2.5)
        self.assertIn("the runner is not alive", p.cli("round", "status").stdout)
        again = p.cli("round", "run", "r1")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("continuing run", again.stdout)
        calls = p.calls()
        self.assertEqual(calls[1]["resume"], "sess-0")
        self.assertIn("started again", calls[1]["prompt"])
        self.assertEqual(len(list((p.root / ".aris/runs").glob("*/manifest.json"))), 1)

    def test_a_stopped_runner_ends_its_agent_and_says_stopped(self):
        p = self.project([{"do": "hang"}])
        proc = p.start("round", "run", "r1")
        p.wait_for(lambda: self.step(p, "a")["attempts"][0].get("session_id"))
        agent_pid = self.step(p, "a")["attempts"][0]["pid"]
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=15), 6)
        self.assertEqual(p.manifest()["status"], "stopped")
        p.wait_for(lambda: not alive(agent_pid))
        self.assertFalse((p.root / ".aris/runs/LOCK").exists())

    def test_outside_the_workbench_no_agent_is_started(self):
        p = self.project([A_OK, B_OK])
        if Path("/usr/local/bin/rka-aris-hook").exists():
            self.skipTest("this is the workbench")
        del p.env["RKA_ARIS_OUTSIDE_WORKBENCH"]
        out = p.cli("round", "run", "r1")
        self.assertEqual(out.returncode, 2)
        self.assertIn("only inside the workbench container", out.stderr)
        self.assertEqual(p.calls(), [])

    def test_denied_tools_are_shown_in_status(self):
        p = self.project([{**A_OK, "denied": ["mcp__codex__codex"]}, B_OK])
        self.assertEqual(p.cli("round", "run", "r1").returncode, 0)
        self.assertIn("tools denied: mcp__codex__codex", p.cli("round", "status").stdout)


SUITE = os.environ.get("FU_RESEARCH_SUITE_ROOT", "/opt/fu-research-suite")


@unittest.skipUnless(Path(SUITE, "skills/grounded-review-and-polish/scripts/verify_prose_fidelity.py").is_file(),
                     "set FU_RESEARCH_SUITE_ROOT to a fu-research-suite checkout")
class AuditGradeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="audit-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.text = "We find that 12 of 54 firms disclose the amount \\cite{a}. The effect is large.\n"
        (self.root / "main.tex").write_text(self.text)
        (self.root / "snap.tex").write_text(self.text)
        self.f, self.r = self.root / "audit.json", self.root / "responses.json"

    def write(self, items, **over):
        doc = {"kind": "claims", "total": len(items), "items": items,
               "audited": [{"path": "main.tex", "sha256": checks.sha256_file(self.root / "snap.tex"), "snapshot": "snap.tex"}], **over}
        self.f.write_text(json.dumps(doc))

    def grade(self):
        problems, summary = checks.audit(self.root, self.f, self.r)
        return " | ".join(problems), summary

    def test_matches_and_recorded_items_end_the_step(self):
        self.write([{"id": "C1", "status": "exact_match"}, {"id": "C2", "status": "rounding_ok"},
                    {"id": "C3", "status": "ambiguous_mapping", "main_line": False}])
        self.assertEqual(self.grade(), ("", {"kind": "claims", "items": 3, "block": 0, "handle": 0, "record": 3, "stale": False}))

    def test_a_blocking_status_cannot_be_argued_away(self):
        self.write([{"id": "C1", "status": "number_mismatch"}])
        self.r.write_text(json.dumps([{"id": "C1", "action": "rejected", "reason": "The auditor misread the table, we think."}]))
        self.assertIn("number_mismatch blocks", self.grade()[0])

    def test_overclaims_and_understatements_and_main_line_mapping_need_a_disposition(self):
        items = [{"id": "C1", "status": "scope_overclaim"}, {"id": "C2", "status": "understated_claim"},
                 {"id": "C3", "status": "config_mismatch", "main_line": True}]
        self.write(items)
        text, summary = self.grade()
        self.assertEqual((summary["handle"], text.count("must be handled")), (3, 3))
        self.r.write_text(json.dumps([{"id": i["id"], "action": "fixed", "reason": "Reworded the sentence to match the table."} for i in items]))
        self.assertEqual(self.grade()[0], "")

    def test_unknown_statuses_missing_main_line_and_partial_listings_are_refused(self):
        self.write([{"id": "C1", "status": "looks_fine"}])
        self.assertIn("unknown status", self.grade()[0])
        self.write([{"id": "C1", "status": "config_mismatch"}])
        self.assertIn("needs main_line", self.grade()[0])
        self.write([{"id": "C1", "status": "exact_match"}], total=40)
        self.assertIn("must list everything it checked", self.grade()[0])

    def test_wording_changed_after_the_audit_is_not_stale_but_a_changed_number_is(self):
        self.write([{"id": "C1", "status": "exact_match"}])
        (self.root / "main.tex").write_text("We find that 12 of the 54 firms disclose the amount \\cite{a}. The effect may be large.\n")
        self.assertEqual(self.grade()[0], "")
        (self.root / "main.tex").write_text(self.text.replace("12", "13"))
        text, summary = self.grade()
        self.assertTrue(summary["stale"])
        self.assertIn("changed since the audit in more than wording", text)

    def test_an_unresolved_input_is_not_a_change_and_numbers_do_not_stale_a_citation_audit(self):
        base = "We find that 12 of 54 firms disclose \\cite{a}. \\input{tables/not_here}\n"
        (self.root / "snap.tex").write_text(base)
        (self.root / "main.tex").write_text(base.replace("We find that", "We show that"))
        self.write([{"id": "C1", "status": "exact_match"}])
        self.assertEqual(self.grade()[0], "", "a missing \\input in both versions is about paths, not content")
        (self.root / "main.tex").write_text(base.replace("12", "13"))
        self.assertIn("changed since the audit", self.grade()[0], "a changed number stales the claim audit")
        self.write([{"id": "a", "status": "KEEP"}], kind="citations")
        self.assertEqual(self.grade()[0], "", "a changed number does not stale the citation audit")
        (self.root / "main.tex").write_text(base.replace("\\cite{a}", "\\cite{b}"))
        self.assertIn("citation", self.grade()[0], "a changed citation does")

    def test_the_snapshot_must_be_the_copy_the_auditor_read(self):
        self.write([{"id": "C1", "status": "exact_match"}])
        (self.root / "snap.tex").write_text("a snapshot swapped in afterwards\n")
        self.assertIn("is not the copy the auditor read", self.grade()[0])

    def test_citations_grade_remove_as_blocking(self):
        self.write([{"id": "smith2020", "status": "REMOVE"}, {"id": "lee2019", "status": "KEEP"}], kind="citations")
        self.assertIn("REMOVE blocks", self.grade()[0])


class HookTests(unittest.TestCase):
    WRITE = "curl -X POST http://rka:9712/api/notes -d '{}'"

    def blocked(self, command):
        from rka_aris_bridge.hook import check_bash
        return bool(check_bash({"tool_input": {"command": command}}))

    def test_codex_runs_only_as_a_registered_job(self):
        for command in ("codex exec -m x 'hi'", "cd /w && codex exec foo", "nohup codex exec foo &", "FOO=1 codex exec x",
                        "rka-aris job run --id a -- codex exec x; codex exec y",
                        "rka-aris job run --id a -- sh -c 'true' && codex exec y"):
            self.assertTrue(self.blocked(command), command)
        for command in ("rka-aris job run --id a --timeout 60 -- codex exec -m x 'hi'",
                        'rka-aris job run --id a -- codex exec -m x "$(cat p.md)"',
                        "rka-aris job run --id a -- codex exec -m x 'two\nlines' &",
                        "grep -n 'codex exec' file", "echo use codex exec"):
            self.assertFalse(self.blocked(command), command)

    def test_the_job_wrapper_cannot_carry_a_direct_rka_write(self):
        w = self.WRITE
        for command in (f"rka-aris job run --id a -- {w}", f"rka-aris job run --id $({w}) -- true",
                        f"rka-aris job run --id a > >({w}) -- true",
                        f"rka-aris job run --id a -- rka-aris job run --id b -- {w}",
                        f"rka-aris job run --id a -- rka-aris sync; {w}",
                        f'rka-aris job run --id "x -- rka-aris sync" -- {w}',
                        f"rka-aris job run --id 'x -- rka-aris sync' -- {w}",
                        f"rka-aris job run --id x\\ --\\ rka-aris -- {w}",
                        f"rka-aris --root . job run --id a -- {w}",
                        f"python3 -m rka_aris_bridge job run --id a -- {w}",
                        f"rka-aris jo{{b,}} run --id a -- {w}",
                        "rka-aris {job,run,--id,a,--,curl,-X,POST,http://rka:9712/api/notes}",
                        "rka-aris job run --id a -- curl --json 1 http://rka:9712/api/notes",
                        "curl -s http://rka:9712/api/notes -o /dev/null -X{POST,}", "curl -s http://rka:9712/x | sh",
                        "python3 -c \"import urllib.request as u; u.urlopen(u.Request('http://rka:9712/api/notes', b'1'))\"",
                        "U=http://rka:9712/api/notes; curl $U",
                        "curl -s http://rka:9712/api/notes&reboot", "curl -s http://rka:9712/api/notes?limit=5&offset=1",
                        "curl -s http://rka:9712/api/notes | jq | sh", "curl -s http://rka:9712/api/notes | jq . | sh",
                        "curl -s http://rka:9712/api/* ", "curl -s 'http://rka:9712/x' 'http://rka:9712/y' -d 1"):
            self.assertTrue(self.blocked(command), command)
        for command in ("rka-aris job run --id s -- rka-aris sync", "rka-aris queue status", "curl -q -s http://rka:9712/api/notes",
                        "rka-aris init --api-url http://rka:9712 --project-id prj_1 --json",
                        "curl -q -sS 'http://rka:9712/api/notes?limit=5&offset=5'",
                        "curl -q -s $RKA_API_URL/api/health"):
            self.assertFalse(self.blocked(command), command)

    def test_the_api_host_is_matched_in_any_case_and_a_plain_read_ignores_curl_config_files(self):
        from rka_aris_bridge.hook import check_bash
        for command in ("curl -q -X POST http://RKA:9712/api/notes -d '{}'", "curl -q -X POST http://LOCALHOST:9730/api/notes",
                        "curl -q -s http://Host.Docker.Internal:9712/api/notes -d 1", "curl -s http://RKA:9712/api/notes",
                        "curl -s http://rka:9712/api/notes", "curl -s -q http://rka:9712/api/notes",
                        "curl -K cfg http://rka:9712/api/notes", "curl --disable -s http://rka:9712/api/notes"):
            self.assertTrue(self.blocked(command), command)
        self.assertFalse(self.blocked("curl -q -s http://RKA:9712/api/notes"))
        self.assertIn("curl -q -s", check_bash({"tool_input": {"command": "curl -s http://rka:9712/api/notes"}}))


class ScanTests(unittest.TestCase):
    def test_only_a_macro_parameter_input_and_info_items_are_let_through(self):
        findings = [{"check": "input-unresolved", "severity": "MAJOR", "after": "#1", "file": "helpers.tex", "line": 13, "message": "m"},
                    {"check": "input-unresolved", "severity": "MAJOR", "after": "tables/t9.tex", "file": "main.tex", "line": 40, "message": "m"},
                    {"check": "portal-reminder", "severity": "INFO", "message": "m", "file": "main.tex"},
                    {"check": "venue-section-missing", "severity": "MINOR", "message": "Declaration of generative AI", "file": "main.tex"}]
        kept = checks.scan_blockers(findings)
        self.assertEqual(len(kept), 2)
        self.assertIn("main.tex:40", kept[0])
        self.assertIn("venue-section-missing", kept[1])


class TemplateTests(unittest.TestCase):
    def test_the_seven_step_template_loads_and_every_brief_fills(self):
        from rka_aris_bridge import runner
        root = Path(tempfile.mkdtemp(prefix="template-test-")).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copytree(REPO / "templates/rounds/empirical", root / ".aris/rounds/r9")
        spec = runner.load_round(root, "r9")
        self.assertEqual(len(spec["step"]), 7)
        for step in spec["step"]:
            brief = runner.build_brief(spec, step, root / ".aris/runs/x", root)
            self.assertNotIn("{{", brief, step["id"])
            self.assertIn(".aris/rounds/r9", brief)
            for check in step["check"]:
                self.assertNotIn("{{", " ".join(check.get("run", [])) + check.get("file", ""))
        audit = next(s for s in spec["step"] if s["id"] == "5-audit")
        self.assertEqual([c["run"][2] for c in audit["check"] if "run" in c], ["audit", "audit"])


class LockTests(unittest.TestCase):
    def test_a_lock_held_under_the_same_pid_by_another_runner_is_not_mine(self):
        from rka_aris_bridge import runner
        from rka_aris_bridge.jobs import now, write_json
        root = Path(tempfile.mkdtemp(prefix="lock-test-"))
        self.addCleanup(shutil.rmtree, root, True)
        run_dir = root / ".aris/runs/run1"
        run_dir.mkdir(parents=True)
        write_json(run_dir / "manifest.json", {"run_id": "run1", "status": "running", "heartbeat": now()})
        # another container's runner: same run, same pid number, its own token
        write_json(root / ".aris/runs/LOCK", {"run_id": "run1", "pid": os.getpid(), "token": "someone-else"})
        with self.assertRaises(runner.RoundError):
            runner.acquire_lock(root, "run1")
        write_json(run_dir / "manifest.json", {"run_id": "run1", "status": "running", "heartbeat": "2026-01-01T00:00:00Z"})
        runner.acquire_lock(root, "run1")                  # the holder is dead: taken over
        self.assertEqual(json.loads((root / ".aris/runs/LOCK").read_text())["token"], runner.TOKEN)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class JobTests(unittest.TestCase):
    def setUp(self):
        self.p = Project([])
        self.addCleanup(self.p.close)

    def test_a_job_leaves_a_receipt_with_its_exit_code(self):
        self.assertEqual(self.p.cli("job", "run", "--id", "j1", "--", "sh", "-c", "echo out; exit 7").returncode, 7)
        waited = self.p.cli("job", "wait", "j1")
        self.assertEqual((waited.returncode, json.loads(waited.stdout)["exit_code"]), (7, 7))
        self.assertEqual((self.p.root / ".aris/jobs/j1.out").read_text(), "out\n")
        self.assertNotEqual(self.p.cli("job", "run", "--id", "j1", "--", "true").returncode, 0, "an id is used once")

    def test_a_job_past_its_deadline_is_ended_with_its_children_and_says_so(self):
        done = self.p.cli("job", "run", "--id", "slow", "--timeout", "1", "--", "sh", "-c", "sleep 60 & echo $! > child.pid; sleep 60")
        self.assertEqual(done.returncode, 124)
        receipt = json.loads((self.p.root / ".aris/jobs/slow.json").read_text())
        self.assertTrue(receipt["timed_out"])
        self.assertFalse(alive(int((self.p.root / "child.pid").read_text())), "the whole process group is ended")

    def test_a_read_only_job_that_writes_to_the_project_is_caught(self):
        root = self.p.root
        (root / "paper.tex").write_text("text\n")
        (root / "ignored.log").write_text("log\n")
        (root / ".gitignore").write_text("ignored.log\n")
        (root / ".aris/tools").mkdir(parents=True)
        (root / ".aris/tools/check.py").write_text("print(1)\n")
        (root / ".aris/traces").mkdir()
        (root / "big.bin").write_bytes(b"x" * (2 << 20))
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
        for args in (["init", "-q"], ["add", "paper.tex", ".gitignore"], ["commit", "-qm", "x"]):
            subprocess.run(git + args, check=True, capture_output=True)
        clean = self.p.cli("job", "run", "--id", "r1", "--expect-no-changes", "--", "sh", "-c",
                           "cat paper.tex big.bin > /dev/null; git status > /dev/null; echo trace > .aris/traces/t.txt")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(json.loads((root / ".aris/jobs/r1.json").read_text())["tree_check"], "unchanged")
        bud = "printf '\\000\\000\\000\\001Bud1\\000\\000' > "
        finder = self.p.cli("job", "run", "--id", "finder", "--expect-no-changes", "--", "sh", "-c",
                            bud + ".DS_Store; mkdir -p data; " + bud + "data/.DS_Store")
        self.assertEqual(finder.returncode, 0, finder.stderr + ": a real Finder file written while a person browses is not a project change")
        for n, command in enumerate(("echo payload > .DS_Store", "echo z > ._paper.tex", "echo w > desktop.ini",
                                     "rm -f data/.DS_Store; ln -s ../paper.tex data/.DS_Store")):
            fake = self.p.cli("job", "run", "--id", f"fake{n}", "--expect-no-changes", "--", "sh", "-c", command)
            self.assertEqual(fake.returncode, 3, command + ": only a genuine .DS_Store is left out")
        both = [self.p.start("job", "run", "--id", f"par{i}", "--expect-no-changes", "--", "sh", "-c", "sleep 1; echo out")
                for i in range(2)]
        self.assertEqual([proc.wait(timeout=30) for proc in both], [0, 0], "two read-only jobs at once do not fail each other")
        writes = ["echo more >> paper.tex", "echo new > note.txt", "rm paper.tex; git checkout -q paper.tex; echo x >> ignored.log",
                  "echo 'import os' >> .aris/tools/check.py", "echo '{}' > .aris/rka.json",
                  "printf '#!/bin/sh\n' > .git/hooks/pre-commit", "git -c user.name=t -c user.email=t@t commit -qam y --allow-empty",
                  "git config core.hooksPath /tmp/x", "printf y | dd of=big.bin bs=1 seek=5 conv=notrunc 2>/dev/null", "chmod +x paper.tex",
                  "touch -r big.bin stamp; printf z | dd of=big.bin bs=1 seek=9 conv=notrunc 2>/dev/null; touch -r stamp big.bin; rm stamp",
                  "git add ignored.log -f", "git rm -q --cached paper.tex",
                  "sed -i.bak 's/\"exit_code\": 0/\"exit_code\": 9/' .aris/jobs/r1.json; rm -f .aris/jobs/r1.json.bak",
                  "rm .aris/jobs/r1.json", "mkdir -p .aris/runs/old && echo '{}' > .aris/runs/old/manifest.json"]
        for n, command in enumerate(writes):
            with self.subTest(command=command):
                done = self.p.cli("job", "run", "--id", f"w{n}", "--expect-no-changes", "--", "sh", "-c", command)
                receipt = json.loads((root / f".aris/jobs/w{n}.json").read_text())
                self.assertEqual((done.returncode, receipt["tree_check"]), (3, "changed"), receipt)

    def test_waiting_reports_a_running_job_and_a_lost_one(self):
        proc = self.p.start("job", "run", "--id", "bg", "--timeout", "60", "--", "sleep", "30")
        self.p.wait_for(lambda: (self.p.root / ".aris/jobs/bg.running").read_text())
        self.assertEqual(self.p.cli("job", "wait", "bg", "--timeout", "0.5").returncode, 75)
        proc.send_signal(signal.SIGKILL)
        proc.wait()
        lost = self.p.cli("job", "wait", "bg", "--timeout", "0.5")
        self.assertEqual(lost.returncode, 3, lost.stdout + lost.stderr)
        self.assertEqual(self.p.cli("job", "wait", "nope").returncode, 2)


class FakeRka:
    def __init__(self, experiments):
        self.experiments = experiments

    def get(self, path, limit=50, offset=0, **_):
        if path == "/api/experiments":
            assert limit <= 200, "the endpoint refuses a larger page"
            return [{"id": e["id"]} for e in self.experiments][offset:offset + limit]
        return next(e for e in self.experiments if path.endswith(e["id"]))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="checks-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "p1.md").write_text("plan one")
        import hashlib
        self.digest = hashlib.sha256(b"plan one").hexdigest()

    def exp(self, **over):
        version = {"version": "1", "protocol": f"Locked plan p1.md (sha256 {self.digest})", "created_at": "2026-01-01T10:00:00.000000Z"}
        run = {"id": "run_1", "plan_version": 1, "status": "succeeded", "created_at": "2026-01-01T11:00:00.000000Z", "failure_summary": None}
        return {"id": "exp_1", "status": "completed", "plan_versions": [version], "runs": [run], **over}

    def test_a_registered_plan_with_a_later_run_passes(self):
        rka = FakeRka([self.exp()])
        self.assertEqual((checks.plans(rka, self.dir), checks.experiments(rka, self.dir)), ([], []))

    def test_the_plan_is_found_past_the_first_page_of_experiments(self):
        others = [{"id": f"exp_x{i}", "status": "completed", "plan_versions": [], "runs": []} for i in range(205)]
        self.assertEqual(checks.plans(FakeRka(others + [self.exp()]), self.dir), [])

    def test_a_plan_edited_after_registration_or_never_registered_fails(self):
        (self.dir / "p1.md").write_text("plan one, quietly changed")
        self.assertIn("is in no RKA experiment plan", checks.plans(FakeRka([self.exp()]), self.dir)[0])

    def test_a_run_before_its_plan_was_registered_fails(self):
        early = self.exp()
        early["runs"][0]["created_at"] = "2026-01-01T09:00:00.000000Z"
        self.assertIn("before its plan version", checks.plans(FakeRka([early]), self.dir)[0])

    def test_unfinished_experiments_and_unexplained_failures_fail(self):
        cases = [(dict(status="planned"), "still 'planned'"), (dict(runs=[]), "has no run"),
                 (dict(runs=[{"id": "r", "plan_version": 1, "status": "running", "created_at": "2026-01-02T00:00:00Z"}]), "still 'running'"),
                 (dict(runs=[{"id": "r", "plan_version": 1, "status": "failed", "created_at": "2026-01-02T00:00:00Z", "failure_summary": ""}]), "without a failure_summary")]
        for over, text in cases:
            with self.subTest(text=text):
                self.assertIn(text, " ".join(checks.experiments(FakeRka([self.exp(**over)]), self.dir)))
        self.assertEqual(checks.experiments(FakeRka([self.exp(status="abandoned", runs=[])]), self.dir), [])

    def test_every_finding_needs_a_real_disposition(self):
        f, r = self.dir / "f.json", self.dir / "r.json"
        f.write_text(json.dumps([{"id": "F1"}, {"id": "F2"}, {"id": "F3"}]))
        good = [{"id": "F1", "action": "fixed", "reason": "Rewrote the sample rule in section 2."},
                {"id": "F2", "action": "rejected", "reason": "The plan already states this in line 14."},
                {"id": "F3", "action": "queued", "reason": "Whether to drop the firm is for the PI.", "checkpoint": "chk_test"}]
        r.write_text(json.dumps(good))
        self.assertEqual(checks.dispositions([f], r), [])
        for bad, text in [(good[:2], "finding F3: no disposition"),
                          ([good[0], good[1], {**good[2], "checkpoint": None}], "names its PI-queue checkpoint"),
                          ([{**good[0], "action": "noted"}, *good[1:]], "action must be one of"),
                          ([{**good[0], "reason": "done"}, *good[1:]], "the reason must say")]:
            with self.subTest(text=text):
                r.write_text(json.dumps(bad))
                self.assertIn(text, " ".join(checks.dispositions([f], r)))
        self.assertIn("findings file missing", " ".join(checks.dispositions([self.dir / "none.json"], r)))


class FakeLitRka:
    """An in-memory RKA for the literature gate: literature, sources, checkpoints, journal notes, claims."""
    def __init__(self):
        self.lit, self.sources, self.checkpoints, self.notes, self.claims, self.decisions = {}, {}, {}, {}, {}, {}
        self.quotes = {}                      # literature id -> verbatim passages recorded with process_paper

    def get(self, path, **params):
        kind, _, rest = path.removeprefix("/api/").partition("/")
        if path == "/api/checkpoints":
            return [c for c in self.checkpoints.values() if c["status"] == params.get("status")]
        if kind == "graph":
            lit_id = rest.removeprefix("ego/")
            edges = [{"source": "jrn_r", "target": lit_id, "link_type": "informed_by"}] + [
                {"source": f"clm_q{i}", "target": "jrn_r", "link_type": "derived_from"}
                for i, _ in enumerate(self.quotes.get(lit_id, []))]
            return {"edges": edges}
        if kind == "claims" and rest.startswith("clm_q"):
            return {"content": next(q for i, q in enumerate(sum(self.quotes.values(), [])) if f"clm_q{i}" == rest)}
        table = {"literature": self.lit, "sources": self.sources, "checkpoints": self.checkpoints, "notes": self.notes,
                 "claims": self.claims, "decisions": self.decisions}[kind]
        return table[rest]

    def post(self, path, body):
        if path == "/api/sources":
            src = {"id": f"src_{len(self.sources) + 1:03d}".upper().replace("SRC_", "src_"), "filename": body["filename"],
                   "content_hash": "sha256:" + __import__("hashlib").sha256(__import__("base64").b64decode(body["content_base64"])).hexdigest(),
                   "provenance": body["provenance"]}
            self.sources[src["id"].upper().replace("SRC_", "src_")] = src
            return src
        cp = {"id": f"chk_{len(self.checkpoints) + 1}", "status": "open", **body}
        self.checkpoints[cp["id"]] = cp
        return cp

    def put(self, path, body):
        self.lit[path.rsplit("/", 1)[1]].update({**body, "tags": [t.lower() for t in body["tags"]]} if "tags" in body else body)

    def answer(self, cp_id, resolution, by="pi"):
        self.checkpoints[cp_id].update(status="resolved", resolution=resolution, resolved_by=by)


class LiteratureGateTests(unittest.TestCase):
    ABSTRACT = "We study whether sparse attention keeps accuracy on long documents."
    BODY = ["Section 3 describes the selection rule: for each query we keep the sixty-four keys with the largest scores.",
            "On the retrieval task the sparse model reaches 60.4 percent against 61.2 percent for the dense baseline."]

    def setUp(self):
        from unittest import mock
        from rka_aris_bridge import literature as lit
        self.lit = lit
        self.dir = Path(tempfile.mkdtemp(prefix="litgate-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        patch = mock.patch.object(lit, "CACHE", self.dir / "cache")
        patch.start()
        self.addCleanup(patch.stop)
        self.rka = FakeLitRka()
        self.rka.lit["lit_1"] = {"id": "lit_1", "title": "Sparse Attention", "abstract": self.ABSTRACT, "tags": [], "doi": "10.1/x"}
        filler = " ".join(f"Paragraph {i} discusses implementation details and hyperparameters at length." for i in range(80))
        self.file = self.dir / "paper.txt"
        self.file.write_text(f"Sparse Attention\n\nAbstract\n{self.ABSTRACT}\n\n1 Introduction\n{filler}\n\n{self.BODY[0]}\n\n{self.BODY[1]}\n")

    def state(self):
        return self.lit.standing(self.rka, "lit_1")

    def confirmations(self):
        return [c for c in self.rka.checkpoints.values() if c["description"].startswith("[FULLTEXT-CONFIRM ")]

    def test_a_file_the_agent_supplies_waits_for_the_pi_to_confirm_it_is_the_paper(self):
        lit = self.lit
        with self.assertRaises(ValueError):
            lit.fetch(self.rka, "lit_1", self.file)                      # no mission: nothing is registered
        self.assertEqual((self.rka.sources, self.rka.checkpoints), ({}, {}))
        s, how = lit.fetch(self.rka, "lit_1", self.file, "mis_1")
        self.assertEqual(s.state, lit.State.UNCONFIRMED)
        self.assertIn("paper.txt", s.line() + how)
        lit.fetch(self.rka, "lit_1", self.file, "mis_1")                 # again: still one request
        (cp,) = self.confirmations()
        self.assertFalse(cp["blocking"])
        self.assertTrue(cp["description"].startswith("[FULLTEXT-CONFIRM lit_1] "))
        sha = self.rka.lit["lit_1"]["tags"][1].removeprefix("fulltext-sha256:")
        self.assertIn("paper.txt", cp["description"])
        self.assertIn(sha, cp["description"])
        self.rka.quotes["lit_1"] = self.BODY                             # quoting does not make it read
        self.assertEqual(self.state().state, lit.State.UNCONFIRMED)
        self.assertEqual([x.lit_id for x in lit.held(self.rka, {"lit_1"})], ["lit_1"])
        self.rka.answer(cp["id"], "confirm: this is the paper", by="executor")
        self.assertEqual(self.state().state, lit.State.UNCONFIRMED, "only the PI's answer counts")
        self.rka.answer(cp["id"], "I confirm it is the paper")
        self.assertEqual(self.state().state, lit.State.UNCONFIRMED, "a resolution must start with confirm")
        self.rka.answer(cp["id"], "Confirm: it is the paper")
        self.assertEqual(self.state().state, lit.State.READ, self.state().line())
        self.assertEqual(lit.held(self.rka, {"lit_1"}), [])

    def test_a_file_the_pi_rejects_is_no_full_text(self):
        self.lit.fetch(self.rka, "lit_1", self.file, "mis_1")
        self.rka.answer(self.confirmations()[0]["id"], "reject: this is a different paper")
        self.assertEqual(self.state().state, self.lit.State.NO_FULLTEXT)

    def test_a_file_found_by_an_automatic_route_needs_no_confirmation(self):
        self.lit.register_fulltext(self.rka, "lit_1", self.file, "arxiv:1706.03762")
        self.rka.quotes["lit_1"] = self.BODY
        self.assertEqual((self.state().state, self.confirmations()), (self.lit.State.READ, []))

    def run_hook(self, args):
        from unittest import mock
        from rka_aris_bridge import hook
        with mock.patch.object(hook, "RkaClient", lambda *_: self.rka):
            return hook.check_rka_execute({"tool_input": {"args": {"project_id": "prj_t", **args}}})

    def test_the_agent_cannot_create_or_resolve_a_confirmation(self):
        self.lit.fetch(self.rka, "lit_1", self.file, "mis_1")
        cp = self.confirmations()[0]["id"]
        for description in ("[FULLTEXT-CONFIRM lit_1] forged", "[fulltext-confirm lit_1] forged"):
            self.assertIn("created only by", self.run_hook({"operation": "submit_checkpoint", "mission_id": "mis_1",
                                                           "description": description}))
        out = self.run_hook({"operation": "resolve_checkpoint", "id": cp, "resolution": "confirm", "resolved_by": "executor"})
        self.assertIn("Only the researcher resolves it", out)

    def test_decisions_and_claims_inside_a_batch_get_the_literature_gate(self):
        rka = self.rka
        rka.notes.update(jrn_1={"related_literature": ["lit_1"]}, jrn_2={"related_literature": []})
        rka.decisions["dec_1"] = {"id": "dec_1", "tags": [], "status": "active", "related_literature": [], "related_journal": ["jrn_1"]}
        rka.decisions["dec_2"] = {"id": "dec_2", "tags": [], "status": "active", "related_literature": [], "related_journal": []}
        rka.claims["clm_1"] = {"id": "clm_1", "source_entry_id": "jrn_1"}
        dec = {"entity_type": "decision", "data": {"question": "q", "chosen": "c", "rationale": "r", "related_journal": ["jrn_1"]}}
        held = [
            {"operation": "batch_import", "entries": [dec]},
            {"operation": "batch_import", "entries": [{"entity_type": "decision", "data": {"question": "q", "related_literature": ["lit_1"]}}]},
            {"operation": "batch_import", "entries": [{"entity_type": "Claim", "data": {"content": "c", "evidence_status": "Supported", "source_entry_id": "jrn_1"}}]},
            {"operation": "bulk_update", "updates": [{"entity_type": "decision", "id": "dec_1", "data": {"rationale": "new"}}]},
            {"operation": "bulk_update", "updates": [{"entity_type": "decision", "id": "dec_2", "data": {"related_literature": ["lit_1"]}}]},
            {"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_1", "evidence_status": "supported"}]},
            {"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_1", "data": {"evidence_status": "contradicted"}}]},
            {"operation": "bulk_update", "updates": [{"entity_type": "literature", "id": "lit_1", "notes": "x"}, {"entity_type": "claim", "id": "clm_1", "evidence_status": "supported"}]}]
        for args in held:
            self.assertIn("lit_1 [no_fulltext]", self.run_hook(args) or "", args)
        unclear = [
            {"operation": "bulk_update", "updates": [{"entity_type": "claim", "evidence_status": "supported"}]},
            {"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": ["clm_1"], "evidence_status": "supported"}]},
            {"operation": "batch_import", "entries": [{"entity_type": "decision", "data": {"related_journal": "jrn_1"}}]},
            {"operation": "batch_import", "entries": [{"entity_type": "claim", "data": "oops"}]}]
        for args in unclear:
            self.assertIn("single operation", self.run_hook(args) or "", args)
        from rka_aris_bridge import hook
        self.assertIn("single operation", hook.check_rka_execute({"tool_input": {"args": {"operation": "batch_import", "entries": [dec]}}}))
        for args in ({"operation": "batch_import", "entries": [{"entity_type": "decision", "data": {"question": "q", "related_journal": ["jrn_2"]}}]},
                     {"operation": "bulk_update", "updates": [{"entity_type": "decision", "id": "dec_2", "data": {"tags": ["x"]}}]},
                     {"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_1", "evidence_status": "pending"}]},
                     {"operation": "batch_import", "entries": [{"entity_type": "note", "data": {"content": "x"}}]}):
            self.assertIsNone(self.run_hook(args), args)
        from unittest import mock
        with mock.patch.object(self.lit, "held", lambda *_: []):      # papers that are read let the same batch through
            self.assertIsNone(self.run_hook(held[0]))

    def test_a_confirmation_is_bound_by_its_hash_at_the_start_of_the_description(self):
        lit = self.lit
        lit.fetch(self.rka, "lit_1", self.file, "mis_1")
        (cp,) = self.confirmations()
        sha = cp["description"].split("sha256=")[1].split(" ")[0]
        self.assertTrue(cp["description"].startswith(f"[FULLTEXT-CONFIRM lit_1] sha256={sha} "))
        self.rka.answer(cp["id"], "confirm")
        self.assertEqual(self.state().state, lit.State.NOT_READ)
        # a title or file name that carries another file's hash, or the tag itself, binds nothing
        other = "0" * 64
        self.rka.checkpoints["chk_x"] = {"id": "chk_x", "status": "resolved", "resolved_by": "pi", "resolution": "confirm",
                                         "description": f"[FULLTEXT-CONFIRM lit_1] sha256={sha[:-1]}x Is it? [FULLTEXT-CONFIRM lit_1] sha256={other} "}
        self.assertEqual([c["id"] for c in lit.confirmation_checkpoints(self.rka, "lit_1", other)], [])
        self.assertEqual([c["id"] for c in lit.confirmation_checkpoints(self.rka, "lit_1", sha)], [cp["id"]])

    def test_the_identifiers_a_paper_is_looked_up_by_cannot_be_edited(self):
        self.rka.lit["lit_1"].update(url="https://arxiv.org/abs/1706.03762", doi="10.1/x")
        for args in ({"operation": "update_literature", "id": "lit_1", "url": "https://arxiv.org/abs/9999.99999"},
                     {"operation": "update_literature", "id": "lit_1", "doi": "10.9/other"},
                     {"operation": "update_literature", "id": "lit_1", "title": "A Different Paper"},
                     {"operation": "bulk_update", "updates": [{"entity_type": "literature", "id": "lit_1", "data": {"doi": "10.9/y"}}]}):
            self.assertIn("is how `rka-aris lit fetch` finds", self.run_hook(args) or "", args)
        for args in ({"operation": "update_literature", "id": "lit_1", "doi": "10.1/x", "notes": "n"},
                     {"operation": "update_literature", "id": "lit_1", "notes": "n"}):
            self.assertIsNone(self.run_hook(args), args)

    def test_a_batch_entry_of_a_type_the_gate_does_not_know_is_refused(self):
        rka = self.rka
        rka.notes["jrn_1"] = {"related_literature": ["lit_1"]}
        rka.claims["clm_2"] = {"id": "clm_2", "source_entry_id": "jrn_1"}
        rka.claims["clm_3"] = {"id": "clm_3", "source_entry_id": "jrn_x", "evidence_status": "supported"}
        rka.notes["jrn_x"] = {"related_literature": []}
        for args in ({"operation": "bulk_update", "updates": [{"entity_type": "checkpoint", "id": "chk_1", "data": {"status": "resolved"}}]},
                     {"operation": "bulk_update", "updates": [{"entity_type": "widget", "id": "w_1"}]},
                     {"operation": "batch_import", "entries": [{"data": {"x": 1}}]}):
            self.assertIn("single operation", self.run_hook(args) or "", args)
        rka.checkpoints["chk_1"] = {"id": "chk_1", "status": "open", "description": ""}
        # a cluster synthesis and a research question are gated as their single operations are
        rka.get_orig = rka.get
        rka.get = lambda path, **kw: ([{"id": "clm_2"}] if path.endswith("/claims") else rka.get_orig(path, **kw))
        rka.decisions["rq_1"] = {"related_literature": ["lit_1"], "related_journal": []}
        for args in ({"operation": "bulk_update", "updates": [{"entity_type": "cluster", "id": "cl_1", "data": {"confidence": "Strong"}}]},
                     {"operation": "bulk_update", "updates": [{"entity_type": "research_question", "id": "rq_1", "status": "answered"}]}):
            self.assertIn("lit_1 [no_fulltext]", self.run_hook(args) or "", args)
        self.assertIsNone(self.run_hook({"operation": "bulk_update", "updates": [{"entity_type": "note", "id": "jrn_1", "content": "x"}]}))

    def test_a_claim_update_that_moves_its_source_is_checked_against_old_and_new_literature(self):
        rka = self.rka
        rka.lit["lit_2"] = {"id": "lit_2", "title": "Read", "abstract": "", "tags": []}
        rka.notes.update(jrn_unread={"related_literature": ["lit_1"]}, jrn_read={"related_literature": ["lit_2"]})
        rka.claims["clm_u"] = {"id": "clm_u", "source_entry_id": "jrn_unread", "evidence_status": "pending"}
        rka.claims["clm_s"] = {"id": "clm_s", "source_entry_id": "jrn_read", "evidence_status": "supported"}
        from unittest import mock
        from rka_aris_bridge import literature as lit
        read = lambda c, i: lit.Standing(i, i, lit.State.READ if i == "lit_2" else lit.State.NO_FULLTEXT)
        with mock.patch.object(lit, "standing", read):
            for args in ({"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_u", "data": {
                              "evidence_status": "supported", "source_entry_id": "jrn_read"}}]},          # old paper unread
                         {"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_s", "data": {
                              "evidence_status": "supported", "source_entry_id": "jrn_unread"}}]},        # new paper unread
                         {"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_s", "data": {
                              "source_entry_id": "jrn_unread"}}]},                                         # moved, status unchanged
                         {"operation": "batch_import", "entries": [{"entity_type": "claim", "data": {
                              "evidence_status": "supported", "related_journal": ["jrn_unread"]}}]}):
                self.assertIn("lit_1 [no_fulltext]", self.run_hook(args) or "", args)
            self.assertIsNone(self.run_hook({"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": "clm_s", "data": {"content": "x"}}]}))

    def test_a_batch_that_names_one_id_twice_is_refused(self):
        rka = self.rka
        rka.notes["jrn_1"] = {"related_literature": ["lit_1"]}
        rka.claims["clm_p"] = {"id": "clm_p", "source_entry_id": "jrn_1", "evidence_status": "pending"}
        for entries in ([{"entity_type": "claim", "id": "clm_p", "data": {"evidence_status": "supported"}},
                         {"entity_type": "claim", "id": "clm_p", "data": {"related_journal": ["jrn_1"]}}],
                        [{"entity_type": "claim", "id": " clm_p", "data": {"related_journal": ["jrn_1"]}},
                         {"entity_type": "claim", "id": "clm_p ", "data": {"evidence_status": "supported"}}]):
            self.assertIn("same id", self.run_hook({"operation": "bulk_update", "updates": entries}) or "")


if __name__ == "__main__":
    unittest.main(verbosity=1)
