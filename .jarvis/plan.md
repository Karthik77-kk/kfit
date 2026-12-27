# Plan: Stop Overwriting `android:label` to `"K"` in `build_apk.yml`

## Investigation & Root Cause
- Observability (`C:\kfit-agent\observability\telemetry.json`, `logs/daemon.log`): `kfit-app` PR #486 was merged and published as `v4.0.775` (`Release v4.0.775 published and verified.`), updating `AndroidManifest.xml` (`<application android:label="KFit">`, `.JournalActivity` `android:label="KFit Notes"`, widget providers `"K Notes"` / `"K Journal"`), `lib/main.dart`, and `kfit-app`'s disabled workflow copy.
- However, real `kfit-app` releases are built by `kfit/.github/workflows/build_apk.yml` on public runners.
- In `kfit/.github/workflows/build_apk.yml`:
  - Step `Configure app signing + patch app name` (line 587) runs:
    ```bash
    # Patch app label to "K"
    sed -i 's/android:label="[^"]*"/android:label="K"/' android/app/src/main/AndroidManifest.xml
    ```
    (lines 737-738), followed by `echo "=== Signing + label + permissions configured ==="` (line 757).
  - Because `sed` matches every line containing `android:label="..."` in `AndroidManifest.xml`, it overwrote `<application>`, `.JournalActivity`, `.KFitFoodNotesWidgetProvider`, and `.KFitJournalWidgetProvider` back to `"K"`.
- No other workflow in `.github/workflows/` touches `android:label` or rewrites `AndroidManifest.xml`.
- `kfit/.github/workflows/pr-quality-gate.yml` already executes `python3 -m unittest discover -s .github/scripts -p 'test_*.py' -v` whenever `.github/workflows/` or `.github/scripts/` changes.

## Implementation Plan
1. Add `.github/scripts/test_build_apk_workflow.py` (discovered by `unittest` and `pytest` via `test_*.py`) with regression guards ensuring:
   - No workflow in `.github/workflows/` contains `android:label` rewrites, `# Patch app label`, `patch app name`, or `Signing + label + permissions`.
   - `build_apk.yml` preserves `android_committed/app/src/main/AndroidManifest.xml` after `flutter create`.
   - The `AndroidManifest.xml` permission-patching snippet in `build_apk.yml` preserves all launcher and widget `android:label` attributes (`KFit`, `KFit Notes`, `K Notes`, `K Journal`) when executed against a realistic manifest.
2. Verify the new tests fail on the unpatched `build_apk.yml`.
3. Update `.github/workflows/build_apk.yml`:
   - Rename step `Configure app signing + patch app name` to `Configure app signing + permissions`.
   - Remove `# Patch app label to "K"` and `sed -i 's/android:label="[^"]*"/android:label="K"/' android/app/src/main/AndroidManifest.xml`.
   - Update trailing echo to `echo "=== Signing + permissions configured ==="`.
4. Validate YAML (`npx -y js-yaml .github/workflows/build_apk.yml` and Python `yaml.safe_load` across all workflows), run `unittest`, `pytest`, and `ruff check` on `.github/scripts/test_build_apk_workflow.py`.
