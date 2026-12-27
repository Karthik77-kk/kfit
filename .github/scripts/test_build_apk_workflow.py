"""Regression tests for .github/workflows/build_apk.yml manifest handling.

Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py' -v
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

try:
    import yaml
except ImportError:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise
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


def load_workflow(path: Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    data["on"] = data.pop(True, data.get("on"))
    return data


def _extract_manifest_patch_python(step_run: str) -> str:
    match = re.search(
        r"# Patch AndroidManifest with required permissions[^\n]*\n"
        r"python3 - << 'PYEOF'\n(.*?)\nPYEOF",
        step_run,
        re.DOTALL,
    )
    if not match:
        raise AssertionError("Could not locate AndroidManifest python3 patch block in build_apk.yml")
    return textwrap.dedent(match.group(1))


@unittest.skipIf(yaml is None, "PyYAML not installed")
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

    def test_manifest_permission_patch_preserves_all_labels(self) -> None:
        workflow = load_workflow(WORKFLOWS / "build_apk.yml")
        steps = workflow["jobs"]["build"]["steps"]
        sign_step = next(
            (s for s in steps if "signing" in s.get("name", "").lower() and "run" in s),
            None,
        )
        self.assertIsNotNone(sign_step)
        self.assertIn("=== Signing + permissions configured ===", sign_step["run"])

        py_script = _extract_manifest_patch_python(sign_step["run"])
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(SAMPLE_MANIFEST, encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-c", py_script],
                cwd=tmp,
                stdin=subprocess.DEVNULL,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            updated = manifest_path.read_text(encoding="utf-8")

        self.assertIn("Manifest patched with pedometer permission", proc.stdout)
        self.assertIn('android:name="android.permission.ACTIVITY_RECOGNITION"', updated)
        self.assertIn('android:label="KFit"', updated)
        self.assertIn('android:label="KFit Notes"', updated)
        self.assertIn('android:label="K Notes"', updated)
        self.assertIn('android:label="K Journal"', updated)


if __name__ == "__main__":
    unittest.main()
