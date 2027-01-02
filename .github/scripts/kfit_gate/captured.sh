#!/usr/bin/env bash
# The shell of the steps in kfit-verify.yml:  captured.sh <step script>
# Runs the step the way GitHub does (bash -e) and prints what it printed. When it fails, a
# copy stays behind for the verdict, which shows every machine's failure in one place.
# A file and not a pipe: a build tool that keeps running in the background (Gradle) would
# hold a pipe open and the step would never end.
out="$RUNNER_TEMP/gate/step.txt"
mkdir -p "$RUNNER_TEMP/gate"
bash -e "$1" >"$out" 2>&1
rc=$?
cat "$out"
[ "$rc" -ne 0 ] || rm -f "$out"
exit "$rc"
