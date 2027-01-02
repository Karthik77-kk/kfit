#!/usr/bin/env bash
# New and changed lines need tests (item 16 of the 2026-11-19 review): Python 60 %, Dart 40 %.
# Run from the JARVIS checkout. The reports come from several machines; a line counts as covered
# when any of them covered it. Needs every report that was to be made: a missing one fails.
#   coverage.sh <python reports expected> <dart reports expected>
. "$(dirname "$0")/check.sh"
rc=0
judge() {  # name, expected reports, file name, diff-cover arguments...
  local name="$1" expected="$2" file="$3"; shift 3
  [ "$expected" -gt 0 ] || { echo "⏭️ $name (its tests were not needed)"; return 0; }
  local reports=()
  mapfile -t reports < <(find "$RUNNER_TEMP/parts" -name "$file" -type f -size +0 | sort)
  enough() {
    [ "${#reports[@]}" -eq "$expected" ] && return 0
    echo "Expected $expected coverage report(s), got ${#reports[@]}."; return 1
  }
  check "$name: all reports are here" enough || { rc=1; return 0; }
  # -P: this folder is the PR's own, and Python must not take a module from it.
  check "$name" python -P -m diff_cover.diff_cover_tool "${reports[@]}" --compare-branch="$BASE_SHA" "$@" || rc=1
}
judge "changed Python lines covered (>= 60 %)" "$1" python-coverage.xml \
  --exclude "service/tests/*" --fail-under=60
judge "changed Dart lines covered (>= 40 %)" "$2" dart-coverage.info \
  --exclude "apps/mobile/test/*" "apps/mobile/integration_test/*" "*.g.dart" --fail-under=40
exit $rc
