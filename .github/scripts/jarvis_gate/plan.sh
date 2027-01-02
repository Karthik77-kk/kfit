#!/usr/bin/env bash
# Decides which checks this commit needs. Run from the JARVIS checkout (full history).
#
# Writes mode, run_flutter, run_native and reason to $GITHUB_OUTPUT. Leaving a check
# out takes an explicit 'false'; any doubt means it runs. Which app results may be kept is
# worked out by MAIN's service/scripts/gate_plan.py (JARVIS records 0370 and 0622), run in
# isolated mode without the token: a pull request cannot plan its own way around the checks.
set -uo pipefail

finish() {  # mode run_flutter run_native reason
  printf 'mode=%s\nrun_flutter=%s\nrun_native=%s\nreason=%s\n' "$@" | tee -a "$GITHUB_OUTPUT"
  exit 0
}
changed() {  # does the pull request change one of these paths? yes when git cannot tell
  local files
  files=$(git diff --name-only "$BASE_SHA...$HEAD_SHA" -- "$@" 2>/dev/null) || return 0
  [ -n "$files" ]
}

[ "$EVERYTHING" = "true" ] && finish full true true "everything was asked for"

# Native code, assets or the voice path: these run the real app on an Android emulator and ask
# its native side to load and run the wake-word models (item 14; three releases shipped with the
# model failing to load on the phone while every unit test passed).
native=false
changed apps/mobile/android apps/mobile/assets/wakeword apps/mobile/integration_test apps/mobile/pubspec.yaml \
  apps/mobile/lib/services/wake_word_service.dart apps/mobile/lib/services/live_audio.dart \
  apps/mobile/lib/services/gemini_live_service.dart && native=true
full() { finish full true "$native" "$1"; }

auth=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)
gitauth() { git -c http.https://github.com/.extraheader="AUTHORIZATION: basic $auth" "$@"; }
gitauth fetch -q origin +refs/heads/main:refs/remotes/origin/main || full "main could not be fetched"
git show origin/main:service/scripts/gate_plan.py > "$RUNNER_TEMP/gate_plan.py" 2>/dev/null \
  || full "main has no gate_plan.py yet"

verdict() {
  gh api "repos/$PRIVATE_REPO/commits/$1/status" \
    --jq '[.statuses[] | select(.context == env.CONTEXT)] | first | .state // "none"' 2>/dev/null || echo none
}
# Earlier commits of this PR that may carry a green verdict: the head's first parents, and the
# commit before the force-push that made this head (a rebase keeps no parent link to it).
GREENS=()
if [ "$PR_NUMBER" != "0" ]; then
  CANDIDATES=$(git rev-list --first-parent --skip=1 --max-count=5 "$HEAD_SHA" 2>/dev/null || true)
  # shellcheck disable=SC2016
  BEFORE=$(gh api graphql -F pr="$PR_NUMBER" -f owner="${PRIVATE_REPO%/*}" -f name="${PRIVATE_REPO#*/}" -f query='
    query($owner: String!, $name: String!, $pr: Int!) {
      repository(owner: $owner, name: $name) { pullRequest(number: $pr) {
        timelineItems(itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT], last: 1) { nodes {
          ... on HeadRefForcePushedEvent { beforeCommit { oid } afterCommit { oid } } } } } } }' \
    --jq '.data.repository.pullRequest.timelineItems.nodes[0] // {} | select(.afterCommit.oid == env.HEAD_SHA) | .beforeCommit.oid // empty' \
    2>/dev/null || true)
  for c in $BEFORE $CANDIDATES; do
    [ "$(verdict "$c")" = "success" ] || continue
    git cat-file -e "$c^{commit}" 2>/dev/null || gitauth fetch -q origin "$c" 2>/dev/null || continue
    GREENS+=(--green "$c")
  done
fi
env -u GH_TOKEN python3 -I "$RUNNER_TEMP/gate_plan.py" --repo-dir . --head "$HEAD_SHA" \
  --main-ref origin/main "${GREENS[@]}" > "$RUNNER_TEMP/plan.txt" || full "the planner failed"

planned() { sed -n "s/^$1=//p" "$RUNNER_TEMP/plan.txt" | head -1; }
# The emulator runs only for a native change, and then only when the planner has no green run
# of this PR with the same app.
[ "$(planned run_native)" = "false" ] && native=false
flutter=true
[ "$(planned run_flutter)" = "false" ] && flutter=false
mode=$(planned mode)
finish "${mode:-full}" "$flutter" "$native" "$(planned reason)"
