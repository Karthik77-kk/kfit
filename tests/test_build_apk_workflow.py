"""Regression tests for .github/workflows/build_apk.yml manifest handling.

Run:
    python -m unittest discover -v
    pytest -v
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

try:
    import yaml
except ImportError:
    yaml = None

SAMPLE_MANIFEST = """\
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <application
        android:label="KFit"
        android:name="${applicationName}"
        android:icon="@mipmap/ic_launcher">
        <activity
            android:name=".MainActivity"
            android:exported="true" />
        <activity
            android:name=".JournalActivity"
            android:label="KFit Notes"
            android:exported="true" />
        <receiver
            android:name=".KFitFoodNotesWidgetProvider"
            android:label="K Notes"
            android:exported="true" />
        <receiver
            android:name=".KFitJournalWidgetProvider"
            android:label="K Journal"
            android:exported="true" />
    </application>
</manifest>
"""


def _strip_yaml_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _fallback_parse_jobs(text: str) -> dict:
    """Minimal stdlib fallback parser for workflow jobs/steps when PyYAML is absent."""
    jobs: dict[str, dict] = {}
    lines = text.splitlines()
    i = 0
    in_jobs = False
    current_job: dict | None = None
    in_steps = False
    steps_indent = -1
    current_step: dict | None = None

    while i < len(lines):
        line = lines[i]
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)

        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        if indent == 0:
            in_jobs = stripped.startswith("jobs:")
            current_job = None
            in_steps = False
            current_step = None
            i += 1
            continue

        if not in_jobs:
            i += 1
            continue

        if indent == 2 and re.match(r"^[A-Za-z0-9_-]+:\s*(#.*)?$", stripped):
            job_name = stripped.split(":", 1)[0]
            current_job = {"steps": []}
            jobs[job_name] = current_job
            in_steps = False
            current_step = None
            i += 1
            continue

        if current_job is not None and indent == 4 and stripped.startswith("steps:"):
            in_steps = True
            steps_indent = indent
            current_step = None
            i += 1
            continue

        if current_job is not None and indent <= 4 and not stripped.startswith("steps:"):
            in_steps = False
            current_step = None
            i += 1
            continue

        if in_steps and indent > steps_indent:
            if stripped.startswith("- "):
                current_step = {}
                current_job["steps"].append(current_step)
                rest = stripped[2:].strip()
                key_indent = indent + 2
            else:
                rest = stripped
                key_indent = indent

            if current_step is not None:
                if rest.startswith("name:"):
                    current_step["name"] = _strip_yaml_quotes(rest.split(":", 1)[1])
                elif rest.startswith("id:"):
                    current_step["id"] = _strip_yaml_quotes(rest.split(":", 1)[1])
                elif re.match(r"^run:\s*\|[-+]?\s*(#.*)?$", rest):
                    block_lines: list[str] = []
                    i += 1
                    while i < len(lines):
                        nxt = lines[i]
                        nxt_stripped = nxt.lstrip(" ")
                        nxt_indent = len(nxt) - len(nxt_stripped)
                        if nxt_stripped == "" or nxt_indent > key_indent:
                            block_lines.append(nxt)
                            i += 1
                        else:
                            break
                    current_step["run"] = textwrap.dedent("\n".join(block_lines)).strip("\n") + "\n"
                    continue
                elif rest.startswith("run:"):
                    current_step["run"] = _strip_yaml_quotes(rest.split(":", 1)[1])

        i += 1

    return {"jobs": jobs}


def load_workflow(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if yaml is not None:
        data = yaml.safe_load(text)
        data["on"] = data.pop(True, data.get("on"))
        return data
    return _fallback_parse_jobs(text)


def _find_bash() -> str:
    """Return a usable bash executable (preferring Git Bash over Windows' WSL stub)."""
    if sys.platform == "win32":
        git_exe = shutil.which("git")
        candidates = [
            Path(git_exe).resolve().parents[1] / "bin" / "bash.exe" if git_exe else None,
            Path(r"C:\Program Files\Git\bin\bash.exe"),
            Path(r"C:\Program Files (x86)\Git\bin\bash.exe"),
        ]
        for candidate in candidates:
            if candidate and candidate.is_file():
                return str(candidate)
    bash_exe = shutil.which("bash")
    if not bash_exe:
        raise AssertionError("bash executable not found")
    return bash_exe


class BuildApkWorkflowTest(unittest.TestCase):
    def test_build_apk_does_not_overwrite_android_label(self) -> None:
        workflow = load_workflow(WORKFLOWS / "build_apk.yml")
        steps = workflow["jobs"]["build"]["steps"]
        for step in steps:
            name = step.get("name", "")
            run = step.get("run", "")
            self.assertNotIn("patch app name", name.lower(), name)
            self.assertNotRegex(run, r"android:label\s*=", name)
            self.assertNotIn("Patch app label", run, name)
            self.assertNotIn("Signing + label + permissions", run, name)

    def test_no_workflow_rewrites_android_label(self) -> None:
        for wf_path in sorted(WORKFLOWS.glob("*.yml")):
            workflow = load_workflow(wf_path)
            for job_name, job in workflow.get("jobs", {}).items():
                for step in job.get("steps", []):
                    run = step.get("run", "")
                    self.assertNotRegex(
                        run,
                        r"android:label\s*=",
                        f"{wf_path.name}:{job_name}:{step.get('name', '<unnamed>')}",
                    )

    def test_scaffold_step_restores_committed_manifest(self) -> None:
        workflow = load_workflow(WORKFLOWS / "build_apk.yml")
        steps = workflow["jobs"]["build"]["steps"]
        scaffold = next(
            (s for s in steps if s.get("name") == "Generate Android scaffold (preserving committed android/)"),
            None,
        )
        self.assertIsNotNone(scaffold)
        self.assertIn(
            "cp android_committed/app/src/main/AndroidManifest.xml android/app/src/main/AndroidManifest.xml",
            scaffold["run"],
        )

    def test_signing_step_preserves_all_manifest_labels(self) -> None:
        workflow = load_workflow(WORKFLOWS / "build_apk.yml")
        steps = workflow["jobs"]["build"]["steps"]
        sign_step = next((s for s in steps if s.get("id") == "sign"), None)
        self.assertIsNotNone(sign_step)

        bash_exe = _find_bash()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manifest_path = tmp_path / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(SAMPLE_MANIFEST, encoding="utf-8", newline="\n")

            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            keytool_stub = bin_dir / "keytool"
            keytool_stub.write_text(
                "#!/bin/sh\n"
                "echo 'SHA256: AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99:"
                "AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99'\n",
                encoding="utf-8",
                newline="\n",
            )
            keytool_stub.chmod(0o755)

            script_path = tmp_path / "run_sign_step.sh"
            script_path.write_text(sign_step["run"], encoding="utf-8", newline="\n")

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
            env["GITHUB_OUTPUT"] = "github_output.txt"
            env["ANDROID_KEYSTORE_BASE64"] = "ZHVtbXk="
            env["ANDROID_KEYSTORE_PASSWORD"] = "dummy-password"
            env["ANDROID_KEY_ALIAS"] = "kfit"

            proc = subprocess.run(
                [bash_exe, "-e", script_path.name],
                cwd=tmp_path,
                env=env,
                stdin=subprocess.DEVNULL,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            updated = manifest_path.read_text(encoding="utf-8")
            gradle_exists = (tmp_path / "android" / "app" / "build.gradle").is_file()
            github_output = (tmp_path / "github_output.txt").read_text(encoding="utf-8")

        self.assertNotIn('android:label="K"', updated)
        self.assertIn('android:label="KFit"', updated)
        self.assertIn('android:label="KFit Notes"', updated)
        self.assertIn('android:label="K Notes"', updated)
        self.assertIn('android:label="K Journal"', updated)
        self.assertIn('android:name="android.permission.ACTIVITY_RECOGNITION"', updated)
        self.assertIn("Manifest patched with pedometer permission", proc.stdout)
        self.assertIn("=== Signing + permissions configured ===", proc.stdout)
        self.assertTrue(gradle_exists)
        self.assertIn("sha256=aabbccdd", github_output)


if __name__ == "__main__":
    unittest.main()
