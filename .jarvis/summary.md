# Summary

## Changes

- **Workflow fix** (in `1e682d6`, [`.github/workflows/build_apk.yml`](.github/workflows/build_apk.yml)):
  - Removed `# Patch app label to "K"` and `sed -i 's/android:label="[^"]*"/android:label="K"/' android/app/src/main/AndroidManifest.xml` from the `id: sign` step.
  - Renamed the step from `Configure app signing + patch app name` to `Configure app signing + permissions` and updated its trailing echo from `=== Signing + label + permissions configured ===` to `=== Signing + permissions configured ===`.
- **Root-discoverable regression tests** ([`tests/__init__.py`](tests/__init__.py), [`tests/test_build_apk_workflow.py`](tests/test_build_apk_workflow.py), [`.github/scripts/test_build_apk_workflow.py`](.github/scripts/test_build_apk_workflow.py)):
  - Placed `BuildApkWorkflowTest` under `tests/test_build_apk_workflow.py` (with `tests/__init__.py`) and a stdlib fallback YAML step parser when `PyYAML` is absent so both `pytest` and `python -m unittest discover` from the repository root discover and execute all 4 tests without skipping (while `.github/scripts/test_build_apk_workflow.py` re-exports `BuildApkWorkflowTest` for `.github/workflows/pr-quality-gate.yml`).
  - `test_signing_step_preserves_all_manifest_labels` executes the actual `id: sign` bash script from `.github/workflows/build_apk.yml` against a sample `AndroidManifest.xml` (`KFit`, `KFit Notes`, `K Notes`, `K Journal`) and verifies all labels are preserved and `android:label="K"` does not appear.

## Verification

- Against pre-fix `5aa7e9e:.github/workflows/build_apk.yml`:
  - `pytest -v`: 3 failed, 1 passed (`test_signing_step_preserves_all_manifest_labels` failed because `sed` overwrote all four labels to `android:label="K"`).
  - `python -m unittest discover -v`: 3 failed (`Ran 4 tests`, `FAILED (failures=3)`).
- On `HEAD` after commit:
  - `pytest -v`: 4 passed.
  - `python -m unittest discover -v`: 4 passed.
  - `python -m unittest discover -s .github/scripts -p "test_*.py" -v`: 31 passed.
  - `ruff check tests .github/scripts/test_build_apk_workflow.py`: All checks passed.
  - `npx -y js-yaml .github/workflows/build_apk.yml`: exit 0.
  - Exported `.jarvis/out.patch` (`git diff --output=.jarvis/out.patch origin/main..HEAD`).
