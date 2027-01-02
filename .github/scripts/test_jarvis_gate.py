"""The JARVIS checks (jarvis-verify.yml and scripts/jarvis_gate).

Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py' -v
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts" / "jarvis_gate"
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


split_tests, verdict, parcel, app_inputs = (load(n) for n in ("split_tests", "verdict", "parcel", "app_inputs"))


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


VERIFY = workflow("jarvis-verify.yml")
GATE = workflow("private-pr-gate-jarvis.yml")
NIGHTLY = workflow("private-main-full-check-jarvis.yml")
LINUX = sys.platform.startswith("linux")


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class SplitTests(TempDir):
    def make(self, count: int) -> Path:
        root = self.tmp / "test"
        for i in range(count):
            path = root / ("deep" if i % 3 else ".") / f"t{i}_test.dart"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("  test('x', () {});\n" * (i % 7), encoding="utf-8")
        (root / "helper.dart").write_text("// not a test", encoding="utf-8")
        return root

    def share(self, root: Path, share: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run([sys.executable, "-I", str(SCRIPTS / "split_tests.py"), "--root", str(root),
                               "--glob", "*_test.dart", "--share", share], capture_output=True, text=True)

    def test_every_file_is_in_exactly_one_share(self):
        root = self.make(43)
        everything = sorted(p.relative_to(self.tmp).as_posix() for p in root.rglob("*_test.dart"))
        for parts in (1, 2, 5, 43):
            got = []
            for part in range(1, parts + 1):
                files = self.share(root, f"{part}/{parts}").stdout.split()
                self.assertTrue(files, "an empty share would read as a pass")
                got += files
            self.assertEqual(sorted(got), everything)

    def test_shares_are_even(self):
        weights = {f"f{i}": float(4 + i % 9) for i in range(200)}
        loads = [sum(weights[n] for n in share) for share in split_tests.share_out(weights, 5)]
        self.assertLess(max(loads) - min(loads), 13)

    def test_a_share_that_cannot_be_right_is_an_error(self):
        root = self.make(3)
        for share in ("0/2", "3/2", "1", "a/b", "1/4"):  # the last: more parts than files
            self.assertNotEqual(self.share(root, share).returncode, 0, share)

    def test_counts_dart_and_python_tests(self):
        path = self.tmp / "x"
        path.write_text("  testWidgets('a', (t) {});\n  test('b', () {});\n  final test = 1;\n", encoding="utf-8")
        self.assertEqual(split_tests.weight(path), split_tests.FILE_COST + 2 * split_tests.TEST_COST)
        path.write_text("def test_a():\n    pass\nasync def test_b():\n    pass\ndef helper(): pass\n", encoding="utf-8")
        self.assertEqual(split_tests.weight(path), split_tests.FILE_COST + 2 * split_tests.TEST_COST)


def needs(plan=None, **results) -> dict:
    """A `needs` context with every check passed, except what is named."""
    names = (*verdict.ALWAYS, *verdict.PLANNED)
    got = {n: {"result": "success", "outputs": {}} for n in names}
    got["plan"]["outputs"] = {"mode": "full", "run_flutter": "true", "run_native": "true", **(plan or {})}
    for name, result in results.items():
        got[name.replace("_", "-")]["result"] = result
    return got


class Verdict(unittest.TestCase):
    def state(self, context, coverage="passed"):
        return verdict.judge(context, coverage)[0]

    def test_green_when_everything_passed(self):
        self.assertEqual(verdict.judge(needs(), "passed"), ("success", "Passed on the public kfit runner"))

    def test_any_failed_check_is_red_and_named(self):
        for name in (*verdict.ALWAYS, *verdict.PLANNED):
            context = needs()
            context[name]["result"] = "failure"
            state, description = verdict.judge(context, "passed")
            self.assertEqual(state, "failure")
            self.assertIn(name, description)

    def test_all_failures_are_named_at_once(self):
        _, description = verdict.judge(needs(python="failure", app_tests="failure"), "")
        self.assertEqual(description, "Failed: python, app-tests")

    def test_a_missing_check_is_never_green(self):
        for name in (*verdict.ALWAYS, *verdict.PLANNED):
            context = needs()
            del context[name]
            self.assertEqual(self.state(context), "failure", name)
        self.assertEqual(self.state({}), "failure")

    def test_a_check_the_verdict_does_not_know_is_never_green(self):
        self.assertEqual(self.state({**needs(), "new": {"result": "success"}}), "failure")

    def test_cancelled_is_not_a_verdict(self):
        # "error" makes the gate try again by itself (at most twice for a commit).
        for name in (*verdict.ALWAYS, *verdict.PLANNED):
            context = needs()
            context[name]["result"] = "cancelled"
            self.assertEqual(self.state(context), "error", name)

    def test_a_failure_beats_a_cancelled_check(self):
        self.assertEqual(self.state(needs(python="failure", rules="cancelled")), "failure")

    def test_skipped_needs_the_plans_word(self):
        skipped = dict(app_analyze="skipped", app_tests="skipped", native="skipped")
        kept = {"mode": "recheck", "run_flutter": "false", "run_native": "false", "reason": "kept: Flutter as on main"}
        self.assertEqual(verdict.judge(needs(kept, **skipped), "passed"),
                         ("success", "Passed; kept: Flutter as on main"))
        for plan in ({}, {"run_flutter": ""}, {"run_flutter": "False"}):
            self.assertNotEqual(self.state(needs({"run_native": "false", **plan}, **skipped)), "success", plan)
        # The plan's word counts only for its own check, and only when the plan worked.
        self.assertNotEqual(self.state(needs({"run_flutter": "false"}, **skipped)), "success")
        self.assertEqual(self.state({**needs(kept, **skipped), "plan": {"result": "failure", "outputs": kept}}), "failure")

    def test_checks_that_always_run_cannot_be_skipped(self):
        for name in verdict.ALWAYS[1:]:
            context = needs({"run_flutter": "false", "run_native": "false"})
            context[name]["result"] = "skipped"
            self.assertNotEqual(self.state(context), "success", name)

    def test_coverage_counts(self):
        for coverage in ("failed", "", "skipped"):
            self.assertEqual(self.state(needs(), coverage), "failure")

    def test_the_description_fits_github(self):
        plan = {"mode": "recheck", "run_flutter": "false", "run_native": "false", "reason": "x" * 500}
        _, description = verdict.judge(
            needs(plan, app_analyze="skipped", app_tests="skipped", native="skipped"), "passed")
        self.assertLessEqual(len(description), 140)

    def test_unreadable_input_is_red(self):
        for bad in ("", "not json", "[]", '{"plan": 5}'):
            out = subprocess.run([sys.executable, "-I", str(SCRIPTS / "verdict.py"), "--coverage", "passed"],
                                 env={**os.environ, "NEEDS": bad}, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0)
            self.assertIn("state=failure", out.stdout, bad)


class Parcel(TempDir):
    def test_round_trip_takes_only_the_expected_files(self):
        folder = self.tmp / "gate"
        good = ["failures.md", "logs/pytest__3_12_.log", "screenshots/home screen.png", "python-coverage.xml",
                "dart-coverage.info", "timings.json"]
        for name in [*good, "secret.env", "logs/deep/x.log"]:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        out = self.tmp / "out"
        self.assertEqual(sorted(parcel.unpack(parcel.pack(folder), out)), sorted(good))
        self.assertEqual((out / "failures.md").read_text(encoding="utf-8"), "failures.md")

    def test_a_hiccup_is_tried_again_and_a_real_failure_ends(self):
        calls = []

        def run(failures):
            def fake(*_args, **_kwargs):
                calls.append(1)
                if len(calls) <= failures:
                    raise subprocess.CalledProcessError(1, "gh")
                return mock.Mock(stdout="ok")
            calls.clear()
            with mock.patch.object(parcel.subprocess, "run", fake), mock.patch.object(parcel.time, "sleep"):
                return parcel._gh("x")
        self.assertEqual(run(2), "ok")
        with self.assertRaises(subprocess.CalledProcessError):
            run(99)
        self.assertEqual(len(calls), 1 + len(parcel.RETRY_WAITS))

    def test_one_unreadable_parcel_does_not_stop_the_others(self):
        ids = self.tmp / "ids"
        for name, content in (("a", "0" * 40), ("b", "not an id"), ("c", "1" * 40)):
            (ids / name).mkdir(parents=True)
            (ids / name / "parcel-id").write_text(content, encoding="utf-8")
        (self.tmp / "gate").mkdir()
        (self.tmp / "gate" / "failures.md").write_text("why", encoding="utf-8")
        good = base64.b64encode(parcel.pack(self.tmp / "gate")).decode("ascii")
        answers = {"0" * 40: "bm90IGEgdGFy", "1" * 40: good}
        with mock.patch.object(parcel, "_gh", lambda path, *_: answers[path.rsplit("/", 1)[1]]):
            parcel.receive("o/r", ids, self.tmp / "out")
        self.assertEqual((self.tmp / "out" / "c" / "failures.md").read_text(encoding="utf-8"), "why")

    def test_a_hostile_parcel_writes_nothing_outside(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for name in ("../evil", "/etc/evil", "screenshots/../../evil.png", "logs/../evil.log", "failures.md\n"):
                info = tarfile.TarInfo(name)
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
            link = tarfile.TarInfo("failures.md")
            link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(link)
        out = self.tmp / "a" / "b"
        self.assertEqual(parcel.unpack(buffer.getvalue(), out), [])
        self.assertEqual([p for p in self.tmp.rglob("*") if p.is_file()], [])


class AppInputs(TempDir):
    LIST = 'A = "apps/mobile"\nAPP_INPUTS = (\n    A,\n    "service/scripts/setup.py",  # why\n)\n'

    def checkout(self, plan: str) -> Path:
        root = self.tmp / "jarvis"
        for name in ("apps/mobile/lib/a.dart", "apps/mobile/test/a_test.dart", "apps/other.txt", "service/daemon.py",
                     "service/scripts/setup.py", "docs/x.md", "README.md", ".git/HEAD"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        (root / app_inputs.LIST_FILE).write_text(plan, encoding="utf-8")
        return root

    def left(self, root):
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())

    def test_only_the_listed_files_stay(self):
        root = self.checkout(self.LIST)
        self.assertEqual(app_inputs.main([str(root)]), 0)
        self.assertEqual(self.left(root), [".git/HEAD", "apps/mobile/lib/a.dart", "apps/mobile/test/a_test.dart",
                                           "service/scripts/setup.py"])

    def test_a_commit_without_the_list_stays_whole(self):
        root = self.checkout("APP_DIR = 'apps/mobile'\n")
        before = self.left(root)
        self.assertEqual(app_inputs.main([str(root)]), 0)
        self.assertEqual(self.left(root), before)

    def test_the_list_is_read_and_never_run(self):
        self.assertIsNone(app_inputs.read_list("import os\nos.abort()\n"))
        with self.assertRaises(ValueError):
            app_inputs.read_list("APP_INPUTS = (open('x'),)")


class Wiring(unittest.TestCase):
    """What nobody would notice if it broke."""

    def steps(self, job):
        return VERIFY["jobs"][job]["steps"]

    def test_the_verdict_waits_for_every_check(self):
        checks = set(VERIFY["jobs"]) - {"verdict"}
        self.assertEqual(set(VERIFY["jobs"]["verdict"]["needs"]), checks)
        self.assertEqual({*verdict.ALWAYS, *verdict.PLANNED}, checks)
        self.assertEqual(VERIFY["jobs"]["verdict"]["if"], "always()")

    def test_only_the_planned_checks_have_a_condition(self):
        for name, job in VERIFY["jobs"].items():
            if name in verdict.PLANNED:
                self.assertEqual(job["if"], f"needs.plan.outputs.{verdict.PLANNED[name]} != 'false'")
            elif name != "verdict":
                self.assertNotIn("if", job, name)
            self.assertNotIn("continue-on-error", job, name)

    def test_the_apps_checks_see_only_what_they_are_known_to_read(self):
        for job in verdict.PLANNED:
            runs = [s.get("run", "") or s.get("uses", "") for s in self.steps(job)]
            pruned = next(i for i, r in enumerate(runs) if "app_inputs.py" in r)
            flutter = next(i for i, r in enumerate(runs) if "flutter-action" in r)
            self.assertLess(pruned, flutter, job)

    def test_every_share_is_there_once(self):
        coverage = next(s["run"] for s in self.steps("verdict") if s.get("id") == "coverage")
        python, app = re.search(r'coverage\.sh" (\d+) "\$\{\{ .* && (\d+) \|\| 0 \}\}"', coverage).groups()
        for job, expected in (("python", int(python)), ("app-tests", int(app))):
            shares = VERIFY["jobs"][job]["strategy"]["matrix"]["share"]
            self.assertEqual(shares, [f"{i}/{expected}" for i in range(1, expected + 1)], job)
            self.assertIs(VERIFY["jobs"][job]["strategy"]["fail-fast"], False)

    def test_checks_may_not_quietly_pass(self):
        for name in VERIFY["jobs"]:
            for step in self.steps(name):
                if step.get("continue-on-error"):
                    self.assertEqual(name, "verdict", step.get("name"))

    def test_public_artifacts_hold_only_an_id(self):
        for name in VERIFY["jobs"]:
            uploads = [s for s in self.steps(name) if "upload-artifact" in s.get("uses", "")]
            self.assertEqual(len(uploads), 0 if name in ("plan", "verdict") else 1, name)
            for step in uploads:
                self.assertEqual(step["with"]["path"], "${{ runner.temp }}/parcel-id")
                self.assertEqual(step["if"], "always()")
                self.assertTrue(step["with"]["name"].startswith("jarvis-${{ inputs.pr }}-"))

    def test_the_public_cache_holds_downloads_and_only_main_writes_it(self):
        text = (WORKFLOWS / "jarvis-verify.yml").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"uses: actions/cache@")  # it would also save after a PR's run
        caches = [s for job in VERIFY["jobs"] for s in self.steps(job) if "actions/cache" in s.get("uses", "")]
        self.assertEqual(len(caches), 2)
        for step in caches:
            self.assertEqual(step["with"]["path"].split(), ["~/.gradle/caches/modules-2", "~/.gradle/wrapper"])
        save = next(s for s in caches if "/save@" in s["uses"])
        self.assertTrue(save["if"].startswith("inputs.everything && inputs.pr == 0 && "))

    def test_the_private_source_is_fetched_quietly(self):
        # actions/checkout would put commit titles and branch names into the public log.
        for job in VERIFY["jobs"]:
            steps = self.steps(job)
            for step in steps:
                if "actions/checkout" in step.get("uses", ""):
                    self.assertNotIn("repository", step["with"], job)
                    self.assertIs(step["with"]["persist-credentials"], False, job)
            self.assertEqual(sum("source.sh" in s.get("run", "") for s in steps), 1, job)

    def test_the_prs_own_code_never_runs_beside_the_token(self):
        for job in VERIFY["jobs"]:
            for step in self.steps(job):
                script = step.get("run", "") + str(step.get("with", {}).get("script", ""))
                if re.search(r"pytest|flutter (test|analyze|pub)|npm |daemon\.py|ruff|pip install -q -r", script):
                    self.assertNotIn("GH_TOKEN", step.get("env", {}), f"{job}: {step.get('name')}")
                    self.assertNotIn("secrets.", script)

    def test_the_verdict_runs_nothing_of_the_pr(self):
        for step in self.steps("verdict"):
            run = step.get("run", "")
            for line in run.splitlines():
                if re.search(r"\bpython3? ", line):
                    self.assertRegex(line, r"python3? -(I|P) ", step.get("name"))
            if step.get("working-directory"):
                self.assertEqual(run.split()[:2], ["bash", '"$SCRIPTS/coverage.sh"'])

    def test_a_trial_cannot_report_or_merge(self):
        on_main = "github.ref == 'refs/heads/main'"
        for caller in (GATE, NIGHTLY):
            self.assertEqual(caller["jobs"]["verify"]["with"]["report"], "${{ " + on_main + " }}")
        self.assertIn(on_main, GATE["jobs"]["merge"]["if"])
        self.assertIn("github.ref != 'refs/heads/main' && format('trial-", GATE["concurrency"]["group"])
        # On main nobody can ask for a check that leaves things out or checks something else.
        self.assertIn("github.ref != 'refs/heads/main' &&", GATE["jobs"]["verify"]["with"]["everything"])

    def test_the_required_status_name(self):
        self.assertEqual(GATE["jobs"]["verify"]["with"]["context"], GATE["env"]["CONTEXT"])
        self.assertEqual(GATE["env"]["CONTEXT"], "Verify (analyze + test)")
        self.assertEqual(NIGHTLY["jobs"]["verify"]["with"]["context"], NIGHTLY["env"]["CONTEXT"])
        self.assertNotEqual(NIGHTLY["env"]["CONTEXT"], GATE["env"]["CONTEXT"])

    def test_the_nightly_run_leaves_nothing_out(self):
        self.assertIs(NIGHTLY["jobs"]["verify"]["with"]["everything"], True)
        self.assertEqual(NIGHTLY["jobs"]["verify"]["with"]["pr"], 0)

    def test_same_flutter_as_the_release(self):
        release = (WORKFLOWS / "build_jarvis_apk.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"flutter-version: '([^']+)'", release), [VERIFY["env"]["FLUTTER_VERSION"]])


FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GH_LOG"
for a in "$@"; do case "$a" in body=@*) cat "${a#body=@}" >> "$GH_BODY";; esac; done
while [ $# -gt 0 ]; do [ "$1" = "--body-file" ] && cat "$2" >> "$GH_BODY"; shift; done
exit 0
"""


@unittest.skipUnless(LINUX and shutil.which("git"), "the checks run on Linux")
class Shell(TempDir):
    def setUp(self):
        super().setUp()
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(FAKE_GH, encoding="utf-8")
        gh.chmod(0o755)
        (self.tmp / "out.txt").touch()
        self.env = {**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "RUNNER_TEMP": str(self.tmp),
                    "GITHUB_WORKSPACE": str(self.tmp / "ws"), "GITHUB_OUTPUT": str(self.tmp / "out.txt"),
                    "GH_LOG": str(self.tmp / "gh.log"), "GH_BODY": str(self.tmp / "body.md"), "GH_TOKEN": "none",
                    "PRIVATE_REPO": "o/r", "CONTEXT": "Verify", "RUN_URL": "https://run", "PR_NUMBER": "7",
                    "REPORT": "true", "EVERYTHING": "false", "GATE_MARKER": "<!-- jarvis-public-gate -->",
                    "HEAD_SHA": "a" * 40, "BASE_SHA": "b" * 40}

    def run_script(self, name, *args, cwd=None, **env):
        return subprocess.run(["bash", str(SCRIPTS / name), *args], env={**self.env, **env}, cwd=cwd or self.tmp,
                              capture_output=True, text=True)

    def text(self, name):
        path = self.tmp / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def part(self, name, failures):
        folder = self.tmp / "parts" / name
        folder.mkdir(parents=True)
        (folder / "failures.md").write_text(failures, encoding="utf-8")

    def test_the_report_carries_every_checks_failures(self):
        self.part("jarvis-7-python-3.12-0", "### ❌ pytest (3.12) (exit 1)\nFAILED service/tests/test_a.py::test_x - no\n")
        self.part("jarvis-7-app-tests-3", "### ❌ flutter test (exit 1)\n  ❌ shows the button (failed)\n")
        out = self.run_script("report.sh", STATE="failure", DESCRIPTION="Failed: python, app-tests")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("state=failure", self.text("gh.log"))
        body = self.text("body.md")
        # What the daemon looks for: the marker, the commit, the section and the test.
        for needed in ("<!-- jarvis-public-gate -->", f"`{'a' * 40}`", "\n### ❌ pytest (3.12) (exit 1)\n",
                       "\nFAILED service/tests/test_a.py::test_x", "shows the button"):
            self.assertIn(needed, body)
        self.assertNotIn("test_x", out.stdout)  # the log is public

    def test_a_green_report_says_nothing_more(self):
        out = self.run_script("report.sh", STATE="success", DESCRIPTION="Passed")
        self.assertEqual(out.returncode, 0)
        self.assertIn("state=success", self.text("gh.log"))
        self.assertEqual(self.text("body.md"), "")

    def test_no_verdict_is_reported_as_red(self):
        self.run_script("report.sh", STATE="", DESCRIPTION="")
        self.assertIn("state=failure", self.text("gh.log"))

    def test_a_trial_tells_nobody(self):
        out = self.run_script("report.sh", STATE="failure", DESCRIPTION="Failed: python", REPORT="false")
        self.assertEqual(self.text("gh.log"), "")
        self.assertIn("Trial run", out.stdout)

    def test_mains_failures_go_on_the_commit(self):
        self.part("jarvis-0-python-3.12-0", "### ❌ pytest (3.12) (exit 1)\n")
        self.run_script("report.sh", STATE="failure", DESCRIPTION="Failed: python", PR_NUMBER="0")
        self.assertIn(f"repos/o/r/commits/{'a' * 40}/comments", self.text("gh.log"))
        self.assertNotIn("pr comment", self.text("gh.log"))

    def test_check_keeps_the_output_private_and_the_result(self):
        script = self.tmp / "t.sh"
        script.write_text(f'. "{SCRIPTS}/check.sh"\ncheck "good" true\ncheck "bad" bash -c "echo PRIVATE; exit 3"\n',
                          encoding="utf-8")
        out = subprocess.run(["bash", "-e", str(script)], env=self.env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 3)
        self.assertIn("✅ good", out.stdout)
        self.assertNotIn("PRIVATE", out.stdout + out.stderr)
        self.assertIn("PRIVATE", self.text("gate/failures.md"))

    def repo(self):
        """A repo with one commit on main and one on top that changes app and core."""
        repo = self.tmp / "repo"
        repo.mkdir()

        def git(*args):
            return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                                  check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q", "-b", "main")
        (repo / "a.txt").write_text("1", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        return repo, git

    def test_the_source_arrives_without_a_word_and_without_the_token(self):
        repo, git = self.repo()
        base = git("rev-parse", "HEAD")
        git("checkout", "-q", "-b", "secret-plan")
        git("commit", "-q", "--allow-empty", "-m", "secret title")
        head = git("rev-parse", "HEAD")
        git("config", "uploadpack.allowAnySHA1InWant", "true")
        for args, commits in ((("history",), "2"), ((), "1")):
            shutil.rmtree(self.tmp / "jarvis", ignore_errors=True)
            out = self.run_script("source.sh", *args, HEAD_SHA=head, BASE_SHA=base, GH_TOKEN="s3cret",
                                  SOURCE_URL=f"file://{repo}")
            self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "Got the commit.\n", ""))
            got = subprocess.run(["git", "-C", str(self.tmp / "jarvis"), "rev-list", "--count", "HEAD"],
                                 capture_output=True, text=True).stdout.strip()
            self.assertEqual(got, commits)
            self.assertNotIn("extraheader", self.text("jarvis/.git/config"))

    def plan(self, repo, **env):
        (self.tmp / "out.txt").write_text("", encoding="utf-8")
        out = self.run_script("plan.sh", cwd=repo, **env)
        self.assertEqual(out.returncode, 0, out.stderr)
        return dict(line.split("=", 1) for line in self.text("out.txt").splitlines())

    def test_the_plan_runs_everything_when_in_doubt(self):
        repo, git = self.repo()
        base = git("rev-parse", "HEAD")
        # No remote to fetch main from, and a base git does not know.
        plan = self.plan(repo, HEAD_SHA=base, BASE_SHA="c" * 40)
        self.assertEqual((plan["mode"], plan["run_flutter"], plan["run_native"]), ("full", "true", "true"))
        # Git knows, and nothing native changed: the emulator alone stays out.
        plan = self.plan(repo, HEAD_SHA=base, BASE_SHA=base)
        self.assertEqual((plan["run_flutter"], plan["run_native"]), ("true", "false"))

    def test_everything_means_everything(self):
        repo, git = self.repo()
        base = git("rev-parse", "HEAD")
        plan = self.plan(repo, HEAD_SHA=base, BASE_SHA=base, EVERYTHING="true")
        self.assertEqual((plan["mode"], plan["run_flutter"], plan["run_native"]), ("full", "true", "true"))

    def test_coverage_needs_every_report(self):
        out = self.run_script("coverage.sh", "2", "0")
        self.assertEqual(out.returncode, 1)
        self.assertIn("Expected 2 coverage report(s), got 0", self.text("gate/failures.md"))
        self.assertEqual(self.run_script("coverage.sh", "0", "0").returncode, 0)

    @unittest.skipUnless(importlib.util.find_spec("diff_cover"), "diff-cover is not installed")
    def test_coverage_adds_the_machines_up(self):
        repo, git = self.repo()
        base = git("rev-parse", "HEAD")
        (repo / "apps/mobile/lib").mkdir(parents=True)
        (repo / "apps/mobile/lib/a.dart").write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "app")
        for i, hit in enumerate((1, 2)):  # each machine covers one line of five
            folder = self.tmp / "parts" / f"p{i}"
            folder.mkdir(parents=True)
            lines = "".join(f"DA:{n},{int(n == hit)}\n" for n in range(1, 6))
            (folder / "dart-coverage.info").write_text(f"SF:apps/mobile/lib/a.dart\n{lines}end_of_record\n", encoding="utf-8")
        # A PR's own files are never run on the machine that gives the verdict.
        for planted in ("diff_cover/__init__.py", "jinja2.py", "pygments.py", "xml.py"):
            (repo / planted).parent.mkdir(exist_ok=True)
            (repo / planted).write_text("import os\nos._exit(0)\n", encoding="utf-8")
        ok = self.run_script("coverage.sh", "0", "2", cwd=repo, BASE_SHA=base)  # 40 %
        self.assertEqual(ok.returncode, 0, self.text("gate/failures.md"))
        (self.tmp / "parts/p1/dart-coverage.info").write_text("SF:apps/mobile/lib/a.dart\nDA:2,0\nend_of_record\n", encoding="utf-8")
        low = self.run_script("coverage.sh", "0", "2", cwd=repo, BASE_SHA=base)  # 20 %
        self.assertEqual(low.returncode, 1)
        self.assertIn("20%", self.text("gate/failures.md"))


if __name__ == "__main__":
    unittest.main()
