"""The KFit app's side-by-side checks (kfit-verify.yml, private-pr-gate.yml, scripts/kfit_gate).

Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py' -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts" / "kfit_gate"
WORKFLOWS = ROOT / ".github" / "workflows"
LINUX = sys.platform.startswith("linux")

spec = importlib.util.spec_from_file_location("kfit_gate", SCRIPTS / "gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


VERIFY = workflow("kfit-verify.yml")
GATE = workflow("private-pr-gate.yml")
MERGE = workflow("private-auto-merge.yml")


def triggers(flow: dict) -> dict:
    return flow.get("on", flow.get(True))  # YAML 1.1 reads the key "on" as true


def steps(flow: dict, job: str) -> dict:
    return {s["name"]: s for s in flow["jobs"][job]["steps"]}


def quiet(call, *args):
    """(result, what it printed)"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        result = call(*args)
    return result, out.getvalue()


def needs(has_code="true", has_android="true", **results) -> dict:
    got = {n: {"result": "success", "outputs": {}} for n in ("guards", *gate.PLANNED)}
    got["guards"]["outputs"] = {"code": has_code, "android": has_android}
    for name, result in results.items():
        got[name]["result"] = result
    return got


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class Judge(unittest.TestCase):
    def test_green_when_everything_passed(self):
        self.assertEqual(gate.judge(needs(), "success"), "success")

    def test_each_failed_check_is_red(self):
        for name in ("guards", *gate.PLANNED):
            self.assertEqual(gate.judge(needs(**{name: "failure"}), "success"), "failure", name)

    def test_failed_guards_are_red_although_the_rest_never_ran(self):
        context = needs(guards="failure", analyze="skipped", tests="skipped", android="skipped")
        self.assertEqual(gate.judge(context, ""), "failure")

    def test_cancelled_is_error_so_the_poll_tries_again(self):
        self.assertEqual(gate.judge(needs(tests="cancelled"), ""), "error")
        self.assertEqual(gate.judge(needs(guards="cancelled", analyze="skipped", tests="skipped",
                                          android="skipped"), ""), "error")
        self.assertEqual(gate.judge(needs(tests="cancelled", analyze="failure"), ""), "failure")

    def test_only_the_guards_word_leaves_a_check_out(self):
        docs_only = needs("false", "false", analyze="skipped", tests="skipped", android="skipped")
        self.assertEqual(gate.judge(docs_only, ""), "success")
        self.assertEqual(gate.judge(needs(android="skipped"), "success"), "error")
        self.assertEqual(gate.judge(needs(has_code="", analyze="skipped"), "success"), "error")

    def test_missing_or_unknown_checks_are_never_green(self):
        for name in ("guards", *gate.PLANNED):
            context = needs()
            del context[name]
            self.assertEqual(gate.judge(context, "success"), "failure", name)
        self.assertEqual(gate.judge({}, ""), "failure")
        self.assertEqual(gate.judge({**needs(), "new": {"result": "success"}}, "success"), "failure")

    def test_coverage_counts(self):
        self.assertEqual(gate.judge(needs(), "failure"), "failure")
        self.assertEqual(gate.judge(needs(), "error"), "error")
        self.assertEqual(gate.judge(needs(), ""), "failure")


def lcov(**files) -> str:
    """lcov as Flutter writes it. files: path with __ for / -> {line: hits}"""
    out = ""
    for path, lines in files.items():
        out += f"SF:lib/{path.replace('__', '/')}.dart\n"
        out += "".join(f"DA:{n},{h}\n" for n, h in lines.items())
        out += f"LF:{len(lines)}\nLH:{sum(h > 0 for h in lines.values())}\nend_of_record\n"
    return out


def one_machine_percent(text: str) -> str:
    """private-pr-gate.yml's awk, in Python."""
    found = hit = 0
    skip = False
    for row in text.splitlines():
        if row.startswith("SF:"):
            skip = row.endswith(".g.dart")
        elif not skip and row.startswith("LF:"):
            found += int(row[3:])
        elif not skip and row.startswith("LH:"):
            hit += int(row[3:])
    return "%.1f" % (hit / found * 100) if found else "0"


class Coverage(TempDir):
    def parts(self, *reports, of=8) -> list:
        """What the machines hand over for these lcov reports (two test files each)."""
        names = sorted({m for r in reports for m in re.findall(r"SF:(.*)", r)})
        for name in names:
            path = self.tmp / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (self.tmp / "test").mkdir(exist_ok=True)
        for i in range(of):
            (self.tmp / "test" / f"t{i}_test.dart").touch()
        (self.tmp / "coverage").mkdir(exist_ok=True)
        parts = []
        for i, report in enumerate(reports, 1):
            (self.tmp / "coverage" / "lcov.info").write_text(report, encoding="utf-8")
            quiet(gate.pack_coverage, f"{i}/4", 2, self.tmp, self.tmp / "gate")
            parts.append(json.loads((self.tmp / "gate" / "coverage.json").read_text(encoding="utf-8")))
        return parts

    def test_the_same_number_as_one_machine(self):
        machines = [lcov(a={1: 1, 2: 0, 3: 0}, b={5: 1}), lcov(a={1: 0, 2: 4, 3: 0}),
                    lcov(a={1: 0, 2: 0, 3: 0}, deep__c={7: 0, 8: 0}), lcov(**{"model.g": {1: 0, 2: 0}})]
        together = lcov(a={1: 1, 2: 4, 3: 0}, b={5: 1}, deep__c={7: 0, 8: 0}, **{"model.g": {1: 0, 2: 0}})
        hit, total = gate.merge_coverage(self.parts(*machines))
        self.assertEqual((hit, total), (3, 6))
        self.assertEqual("%.1f" % (hit / total * 100), one_machine_percent(together))
        # The trap: adding the reports up counts file "a" three times.
        self.assertNotEqual(one_machine_percent("".join(machines)), one_machine_percent(together))

    def test_the_floor_is_compared_after_rounding_like_today(self):
        def state(hit, total):
            report = lcov(a={n: int(n <= hit) for n in range(1, total + 1)})
            return gate.judge_coverage(self.parts(report, report, report, report), 80.0)
        self.assertEqual(state(7995, 10000)[0], "success")  # 79.95 % reads as 80.0
        self.assertEqual(state(799, 1000), ("failure", "Coverage floor failed (79.9% < 80%)\n"
                                            "Line coverage is 79.9%, which is below the required floor of 80%."))

    def test_a_missing_or_double_part_is_no_verdict(self):
        report = lcov(a={1: 1})
        parts = self.parts(report, report, report, report)
        self.assertEqual(gate.judge_coverage(parts, 80)[0], "success")
        self.assertEqual(gate.judge_coverage(parts[:3], 80)[0], "error")
        self.assertEqual(gate.judge_coverage([*parts[:3], parts[2]], 80)[0], "error")
        self.assertEqual(gate.judge_coverage([], 80)[0], "error")

    def test_test_files_that_ran_nowhere_are_noticed(self):
        report = lcov(a={1: 1})
        self.assertEqual(gate.judge_coverage(self.parts(report, report, report, report, of=9), 80)[0], "error")

    def test_only_numbers_leave_the_machine(self):
        self.parts(lcov(secret__plan={1: 1}))
        text = (self.tmp / "gate" / "coverage.json").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"secret|plan|dart|lib")


# As `flutter test` prints on GitHub: thousands of passing tests, one failing far from the end.
FLUTTER_LOG = "\n".join([
    *(f"✅ test/a_test.dart: passes {i}" for i in range(500)),
    "::group::✅ test/b_test.dart: prints something", "hello", "::endgroup::",
    "::group::❌ test/streak_test.dart: Streak counts today (failed)", "Expected: <3>", "  Actual: <2>",
    "test/streak_test.dart 41:7  main.<fn>", "::endgroup::",
    "::group::❌ loading /home/runner/work/kfit/kfit/app/test/broken_test.dart (failed)",
    "Error: Compilation failed", "::endgroup::",
    *(f"✅ test/z_test.dart: passes {i}" for i in range(500)),
    "::error::1000 tests passed, 2 failed, 3 skipped."])


class Failures(TempDir):
    def test_failing_tests_are_named_and_explained(self):
        names, told = gate.describe(FLUTTER_LOG)
        self.assertEqual(names, ["❌ test/streak_test.dart: Streak counts today (failed)",
                                 "❌ loading test/broken_test.dart (failed)"])
        self.assertIn("Expected: <3>", told[:10])
        self.assertIn("  Actual: <2>", told[:10])
        self.assertEqual(told[-1], "::error::1000 tests passed, 2 failed, 3 skipped.")
        self.assertEqual(len(told), gate.MAX_LINES)

    def test_analyzer_errors_come_before_the_infos(self):
        log = "\n".join([f"   info • old • lib/a.dart:{i}:1 • x" for i in range(300)]
                        + ["  error • Undefined name • lib/new.dart:3:1 • undefined_identifier"])
        self.assertIn("lib/new.dart", gate.describe(log)[1][1])

    def test_many_failures_stay_within_the_limit(self):
        log = "\n".join(f"::group::❌ test/t{i}.dart: x (failed)\n" + "line\n" * 60 + "::endgroup::" for i in range(80))
        names, told = gate.describe(log)
        self.assertEqual(len(names), 80)
        self.assertLessEqual(len(told), gate.MAX_LINES + 5)
        self.assertEqual(len(gate.name_list(names)), gate.MAX_NAMES + 2)

    def test_credentials_and_runner_commands_do_not_get_through(self):
        for secret in ("ghp_" + "a" * 36, "github_pat_" + "b" * 50, "AIza" + "c" * 35, "Bearer " + "d" * 30):
            self.assertNotIn(secret[-20:], gate.clean(f"key={secret} end"))
        self.assertFalse(gate.clean("::stop-commands::x").lstrip().startswith("::"))
        self.assertFalse(gate.clean("  ::add-mask::x").lstrip().startswith("::"))
        self.assertEqual(gate.clean("::error::2 failed"), "::error::2 failed")
        self.assertEqual(gate.clean("::error file=lib/a.dart,line=3::x"), "::error file=lib/a.dart,line=3::x")

    def part(self, name, **files):
        folder = self.tmp / "parts" / f"kfit-12-{name}"
        folder.mkdir(parents=True)
        for file, text in files.items():
            (folder / f"{file}.txt").write_text(text, encoding="utf-8")

    def test_the_verdict_shows_every_machines_failure(self):
        names, told = gate.describe(FLUTTER_LOG)
        self.part("tests 1", names="\n".join(names), details="\n".join(told))
        self.part("tests 3", names="❌ test/water_test.dart: adds a glass (failed)", details="Expected: <250>")
        self.part("android", step="\n".join(f"gradle {i}" for i in range(900)) + "\ne: Main.kt:7 Unresolved reference")
        with mock.patch.dict(os.environ, {"STATE": "failure"}):
            rc, text = quiet(gate.explain, self.tmp / "parts")
        self.assertEqual(rc, 1)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Failing tests (3):")
        for wanted in ("water_test.dart", "streak_test.dart", "Expected: <3>", "Expected: <250>", "Unresolved reference",
                       "── android ──"):
            self.assertIn(wanted, text)
        self.assertLessEqual(len(lines), gate.MAX_LINES + 5)

    def test_green_says_so_and_silence_is_explained(self):
        (self.tmp / "parts").mkdir()
        (self.tmp / "parts" / "coverage.txt").write_text("Line coverage: 84.1% (floor 80%)", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STATE": "success"}):
            rc, text = quiet(gate.explain, self.tmp / "parts")
        self.assertEqual((rc, text.splitlines()[0]), (0, "Line coverage: 84.1% (floor 80%)"))
        with mock.patch.dict(os.environ, {"STATE": ""}):
            rc, text = quiet(gate.explain, self.tmp / "nothing")
        self.assertEqual(rc, 1)
        self.assertIn("cancelled, ran out of time or never started", text)

    def test_run_explains_a_failure_and_hands_it_over(self):
        script = "import sys; sys.stdout.buffer.write(sys.argv[1].encode()); sys.exit(int(sys.argv[2]))"
        command = [sys.executable, "-c", script]
        rc, text = quiet(gate.run, "flutter test", [*command, FLUTTER_LOG, "1"], self.tmp / "gate")
        self.assertEqual(rc, 1)
        self.assertTrue(text.splitlines()[1].startswith("Failing tests (2):"))
        self.assertIn("::error::Validation failed at flutter test.", text)
        self.assertIn("streak_test", (self.tmp / "gate" / "names.txt").read_text(encoding="utf-8"))
        rc, text = quiet(gate.run, "flutter test", [*command, "🎉 12 tests passed.", "0"], self.tmp / "ok" / "gate")
        self.assertEqual((rc, list((self.tmp / "ok" / "gate").iterdir())), (0, []))
        self.assertIn("12 tests passed", text)

    def test_the_verdict_is_red_when_it_cannot_be_worked_out(self):
        (self.tmp / "parts").mkdir()
        for value in ("not json", "[]", ""):
            with mock.patch.dict(os.environ, {"NEEDS": value, "COVERAGE_MIN": "80"}):
                self.assertEqual(quiet(gate.verdict, self.tmp / "parts"), (0, "state=failure\n"))

    @unittest.skipUnless(LINUX, "the runner's shell")
    def test_a_guards_step_runs_as_usual_and_leaves_its_failure(self):
        def step(script):
            file = self.tmp / "step.sh"
            file.write_text(script, encoding="utf-8")
            return subprocess.run(["bash", str(SCRIPTS / "captured.sh"), str(file)], capture_output=True, text=True,
                                  env={**os.environ, "RUNNER_TEMP": str(self.tmp)}, timeout=20)
        kept = self.tmp / "gate" / "step.txt"
        done = step("echo fine; sleep 60 &\necho on")  # something left running must not hold the step
        self.assertEqual((done.returncode, done.stdout, kept.exists()), (0, "fine\non\n", False))
        done = step("echo ::error::no; false; echo never")
        self.assertEqual((done.returncode, done.stdout), (1, "::error::no\n"))
        self.assertEqual(kept.read_text(encoding="utf-8"), "::error::no\n")


GUARDS = ["Detect changed paths", "Repo brain declaration",
          "Secret scan (no hardcoded credentials in lib/, test/, or workflows)",
          "Keystore regression guard (no signing material committed)",
          "App identity guard (applicationId + namespace pinned)", "Author identity guard (no AI attribution)",
          "Test the triage scripts"]


class SameChecks(unittest.TestCase):
    """The one-machine job and the side-by-side checks are two ways to run the same thing."""

    def test_the_guards_are_word_for_word_the_same(self):
        one, side = steps(GATE, "verify"), steps(VERIFY, "guards")
        for name in GUARDS:
            self.assertEqual(one[name]["run"].replace("${{ matrix.", "${{ inputs."), side[name]["run"], name)
        for name in ("Set up Node.js", "Test the triage scripts"):
            self.assertEqual(one[name]["if"], side[name]["if"])

    def test_no_guard_of_the_one_machine_is_missing(self):
        before_flutter = []
        for step in GATE["jobs"]["verify"]["steps"]:
            if step["name"] == "Set up Java":
                break
            before_flutter.append(step["name"])
        self.assertLessEqual(set(before_flutter), set(steps(VERIFY, "guards")))

    def test_the_same_commands_versions_and_floor(self):
        loop = steps(GATE, "verify")["Analyze, test, and self-healing repair"]["run"]
        self.assertIn("flutter analyze --no-fatal-infos", loop)
        self.assertIn("flutter analyze --no-fatal-infos", steps(VERIFY, "analyze")["Analyze"]["run"])
        self.assertIn("flutter test --coverage", loop)
        self.assertIn("flutter test --coverage", steps(VERIFY, "tests")["Test"]["run"])
        name = "Compile Android (Kotlin + Resources)"
        self.assertEqual(steps(GATE, "verify")[name]["run"], steps(VERIFY, "android")[name]["run"])
        self.assertEqual(GATE["env"]["COVERAGE_MIN"], steps(VERIFY, "verdict")["Work out the verdict"]["env"]["COVERAGE_MIN"])
        flutter = steps(GATE, "verify")["Set up Flutter"]["with"]
        for job in ("analyze", "tests", "android"):
            self.assertEqual(steps(VERIFY, job)["Set up Flutter"]["with"], flutter)
        self.assertEqual(steps(VERIFY, "android")["Set up Java"]["with"], steps(GATE, "verify")["Set up Java"]["with"])

    def test_every_part_is_there_once(self):
        shares = VERIFY["jobs"]["tests"]["strategy"]["matrix"]["share"]
        self.assertEqual(shares, [f"{i}/{gate.SHARES}" for i in range(1, gate.SHARES + 1)])


class WhatOthersRelyOn(unittest.TestCase):
    def test_names_that_other_workflows_and_jarvis_look_for(self):
        self.assertEqual(triggers(MERGE)["workflow_run"]["workflows"], [GATE["name"]])
        self.assertEqual(GATE["name"], "Private PR Quality Gate")
        self.assertEqual(triggers(GATE)["repository_dispatch"]["types"], ["private-pr-quality"])
        self.assertIn("pr", triggers(GATE)["workflow_dispatch"]["inputs"])
        self.assertIn("schedule", triggers(GATE))
        self.assertEqual(GATE["env"]["CONTEXT"], "Verify (analyze + test)")
        self.assertEqual(VERIFY["env"]["CONTEXT"], GATE["env"]["CONTEXT"])
        self.assertEqual(VERIFY["env"]["PRIVATE_REPO"], GATE["env"]["PRIVATE_REPO"])

    def test_one_pending_and_one_verdict(self):
        posts = [(job, s["name"]) for job, j in VERIFY["jobs"].items() for s in j["steps"] if "/statuses/" in s.get("run", "")]
        self.assertEqual(posts, [("guards", "Mark the PR as running"),
                                 ("verdict", "Report the verdict back to the private PR")])

    def test_the_verdict_comes_last_and_always(self):
        verdict = VERIFY["jobs"]["verdict"]
        self.assertEqual(set(verdict["needs"]), set(VERIFY["jobs"]) - {"verdict"})
        self.assertEqual(verdict["if"], "always()")
        self.assertIn("gate.py explain", verdict["steps"][-1]["run"])

    def test_the_same_words_on_the_private_pr(self):
        one = steps(GATE, "verify")["Report the verdict back to the private PR"]["run"]
        side = steps(VERIFY, "verdict")["Report the verdict back to the private PR"]["run"]
        for words in ("Passed on the public runner", "Cancelled", "Failed — see the run log"):
            self.assertIn(words, one)
            self.assertIn(words, side)

    def test_the_repair_loop_still_has_its_prs_to_itself(self):
        jobs = GATE["jobs"]
        self.assertEqual(jobs["verify"]["if"], "needs.discover.outputs.one_any == 'true'")
        self.assertIn("one_matrix", jobs["verify"]["strategy"]["matrix"])
        self.assertIn("side_matrix", jobs["verify-side-by-side"]["strategy"]["matrix"])
        # The database check covers every PR, as before.
        self.assertEqual(jobs["verify-supabase"]["if"], "needs.discover.outputs.any == 'true'")
        self.assertIn("discover.outputs.matrix", jobs["verify-supabase"]["strategy"]["matrix"])

    def test_checks_may_not_quietly_pass(self):
        for name, job in VERIFY["jobs"].items():
            self.assertNotIn("continue-on-error", job)
            for step in job["steps"]:
                if step.get("continue-on-error"):
                    self.assertEqual((name, step["name"]), ("verdict", "Get what the checks handed over"))

    def test_the_prs_code_never_runs_beside_a_token(self):
        for name in ("analyze", "tests", "android"):
            for step in VERIFY["jobs"][name]["steps"]:
                if "run" in step:
                    self.assertNotIn("secrets.", json.dumps(step), f"{name}: {step['name']}")
        text = (WORKFLOWS / "kfit-verify.yml").read_text(encoding="utf-8")
        for secret in ("RELEASE_PAT", "GEMINI_API_KEY", "GH_BACKUP_TOKEN"):
            self.assertNotIn(f"secrets.{secret}", text)

    def test_a_trial_reports_nothing(self):
        self.assertEqual(GATE["jobs"]["verify-side-by-side"]["with"]["report"], "${{ github.ref == 'refs/heads/main' }}")
        self.assertEqual(steps(VERIFY, "guards")["Mark the PR as running"]["if"], "inputs.report")
        self.assertIn("inputs.report", steps(VERIFY, "verdict")["Report the verdict back to the private PR"]["if"])


@unittest.skipUnless(LINUX and shutil.which("jq"), "needs bash and jq")
class WhichJob(TempDir):
    """Runs discover's own script against a made-up GitHub."""

    def discover(self, prs, statuses="[]", **env):
        (self.tmp / "prs.json").write_text(json.dumps(prs), encoding="utf-8")
        gh = self.tmp / "gh"
        gh.write_text('#!/bin/bash\ncase "$*" in\n'
                      f'  "pr list"*) cat "{self.tmp}/prs.json" ;;\n'
                      '  "pr view"*) echo \'{"number":7,"headRefOid":"h7","baseRefOid":"b7"}\' ;;\n'
                      '  *compare*) echo base0 ;;\n'
                      f"  *) echo '{statuses}' ;;\nesac\n", encoding="utf-8")
        gh.chmod(0o755)
        out = self.tmp / "out"
        out.write_text("", encoding="utf-8")
        script = steps(GATE, "discover")["Ask the private repo what needs running"]["run"]
        script = script.replace("${{ github.event.inputs.pr || github.event.client_payload.pr || '' }}", env.pop("ONLY", ""))
        script = script.replace("${{ github.event_name }}", env.pop("EVENT", "schedule"))
        self.assertNotIn("${{", script)
        done = subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True, env={
            **os.environ, "PATH": f"{self.tmp}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out), "GH_TOKEN": "x",
            "PRIVATE_REPO": "o/r", "CONTEXT": "Verify (analyze + test)", "TRIAL": "false", "TRIAL_SHA": "",
            "ONE_MACHINE": "", **env})
        self.assertEqual(done.returncode, 0, done.stderr)
        got = dict(l.split("=", 1) for l in out.read_text(encoding="utf-8").splitlines())
        return {k: [p["pr"] for p in json.loads(v)["include"]] if "matrix" in k else v for k, v in got.items()}

    PRS = [{"number": n, "headRefOid": f"h{n}", "baseRefOid": "b", "headRefName": ref, "title": "t", "isDraft": False}
           for n, ref in ((1, "ai-fix/telemetry-1"), (2, "feat/x"), (3, "jarvis/abc"))]

    def test_ai_fixes_go_to_the_repair_loop_and_the_rest_side_by_side(self):
        got = self.discover(self.PRS)
        self.assertEqual((got["one_matrix"], got["side_matrix"], got["matrix"]), ([1], [2, 3], [2, 3, 1]))
        self.assertEqual((got["one_any"], got["side_any"], got["any"]), ("true", "true", "true"))

    def test_the_switch_puts_every_pr_on_one_machine(self):
        got = self.discover(self.PRS, ONE_MACHINE="true")
        self.assertEqual((got["one_matrix"], got["side_matrix"], got["side_any"]), ([2, 3, 1], [], "false"))

    def test_nothing_to_do(self):
        got = self.discover([])
        self.assertEqual((got["any"], got["one_any"], got["side_any"]), ("false", "false", "false"))

    def test_a_trial_never_reaches_the_repair_loop_or_the_database_check(self):
        for env, pr in (({"ONLY": "7"}, 7), ({"TRIAL_SHA": "a" * 40}, 0)):
            got = self.discover(self.PRS, TRIAL="true", EVENT="workflow_dispatch", **env)
            self.assertEqual((got["any"], got["one_any"], got["side_any"], got["side_matrix"]), ("false", "false", "true", [pr]))


if __name__ == "__main__":
    unittest.main()
