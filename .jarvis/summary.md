## Summary
Removed the release-build `sed` rewrite in `.github/workflows/build_apk.yml` that overwrote every `android:label` attribute in `android/app/src/main/AndroidManifest.xml` to `"K"`, and added regression tests in `.github/scripts/test_build_apk_workflow.py` so `android:label` overrides cannot return.

### Root Cause
- Observability (`C:\kfit-agent\observability\telemetry.json`, `logs/daemon.log`) confirms `kfit-app` PR #486 was released as `v4.0.775` (`Release v4.0.775 published and verified.`).
- While `kfit-app` PR #486 updated `AndroidManifest.xml` (`KFit`, `KFit Notes`, `K Notes`, `K Journal`), real releases are built by `kfit`'s `.github/workflows/build_apk.yml`.
- Step `Configure app signing + patch app name` in `.github/workflows/build_apk.yml` ran `sed -i 's/android:label="[^"]*"/android:label="K"/' android/app/src/main/AndroidManifest.xml`, overwriting `<application>`, `.JournalActivity`, `.KFitFoodNotesWidgetProvider`, and `.KFitJournalWidgetProvider` labels back to `"K"`.

### Changes
- `.github/workflows/build_apk.yml`:
  - Removed `# Patch app label to "K"` and `sed -i 's/android:label="[^"]*"/android:label="K"/' android/app/src/main/AndroidManifest.xml`.
  - Renamed step `Configure app signing + patch app name` to `Configure app signing + permissions`.
  - Updated trailing echo from `=== Signing + label + permissions configured ===` to `=== Signing + permissions configured ===`.
  - Verified no other step or workflow in `.github/workflows/` modifies `android:label` or `<application>` label.
- `.github/scripts/test_build_apk_workflow.py`:
  - Added 4 tests (automatically run by `.github/workflows/pr-quality-gate.yml` via `unittest discover`) asserting no workflow rewrites `android:label`, `Generate Android scaffold` restores `android_committed/app/src/main/AndroidManifest.xml`, and executing the embedded `AndroidManifest.xml` Python permission-patching snippet preserves `KFit`, `KFit Notes`, `K Notes`, and `K Journal` labels.

## Verified for real
- `python3 -m unittest discover -s .github/scripts -p "test_build_apk_workflow.py" -v` before the `build_apk.yml` edit: 3 tests failed and 1 passed (reproduced the bug).
- `python3 -m unittest discover -s .github/scripts -p "test_*.py" -v` after final edit: 31 tests passed (`Ran 31 tests in 0.482s`, `OK`).
- `python3 -m pytest .github/scripts -v` after final edit: `31 passed in 0.58s`.
- `ruff check .github/scripts/test_build_apk_workflow.py` after final edit: `All checks passed!`.
- `cmd /c "npx -y js-yaml .github/workflows/build_apk.yml"` after final edit: exited 0 (`js-yaml OK`).
- `python3 -c "import yaml, glob; files = sorted(glob.glob('.github/workflows/*.yml') + glob.glob('.github/workflows/*.yaml')); [yaml.safe_load(open(f, encoding='utf-8')) for f in files]; print(f'Validated {len(files)} workflow YAML files')"` after final edit: `Validated 18 workflow YAML files`.

## Not verified
- Running the `.github/workflows/build_apk.yml` `build` job on GitHub Actions against `Karthik77-kk/kfit-app` (requires repo secrets and GitHub Actions runner).
- Installing the built `kfit.apk` on a physical Android device to inspect App Drawer, Home Screen, and widget labels (`KFit`, `KFit Notes`, `K Notes`, `K Journal`).
