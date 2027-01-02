#!/usr/bin/env bash
# Tells the private repository the verdict: commit status, failure details, screenshots.
# PR_NUMBER 0 is a commit without a pull request (main's nightly full check): its failure
# details go on the commit.
set -uo pipefail
parts="$RUNNER_TEMP/parts"
out="$RUNNER_TEMP/report"
mkdir -p "$parts" "$out"

publish_screenshots() {
  # What the widget tests rendered goes to a private branch of the JARVIS repo and is linked on
  # the PR (this repo is public: it is never uploaded here). PNG files only.
  local branch="gate-shots/pr-$PR_NUMBER" links="" count=0 f name
  local shots=()
  mapfile -t shots < <(find "$parts" -path '*/screenshots/*.png' -type f -size -2000001c | sort | head -12)
  [ "${#shots[@]}" -gt 0 ] || return 0
  gh api -X POST "repos/$PRIVATE_REPO/git/refs" -f ref="refs/heads/$branch" -f sha="$HEAD_SHA" >/dev/null 2>&1 || true
  for f in "${shots[@]}"; do
    name=$(basename "$f"); name=${name//[^A-Za-z0-9._-]/_}
    base64 -w0 "$f" > "$out/shot.b64"
    jq -n --arg msg "gate screenshot $name" --arg branch "$branch" --rawfile content "$out/shot.b64" \
      '{message: $msg, branch: $branch, content: $content}' > "$out/shot.json"
    if gh api -X PUT "repos/$PRIVATE_REPO/contents/gate-shots/$HEAD_SHA/$name" --input "$out/shot.json" >/dev/null 2>&1; then
      links="$links"$'\n'"- [$name](https://github.com/$PRIVATE_REPO/blob/$branch/gate-shots/$HEAD_SHA/$name)"
      count=$((count + 1))
    fi
  done
  [ "$count" -gt 0 ] || return 0
  printf '%s\n**Screenshots** rendered by the widget tests for `%s` (layout at a 392 dp phone, real font):%s\n' \
    "<!-- jarvis-gate-screenshots -->" "$HEAD_SHA" "$links" > "$out/shots.md"
  gh pr comment "$PR_NUMBER" --repo "$PRIVATE_REPO" --body-file "$out/shots.md" >/dev/null \
    || echo "::warning::Could not link the screenshots on the private PR."
}

failure_details() {
  echo "$GATE_MARKER"
  echo "**Quality gate failed** for \`$HEAD_SHA\` ([run]($RUN_URL))."
  echo
  echo "$DESCRIPTION"
  echo
  # Every check's failures at once. A check split over machines reports each part under the same
  # heading: the daemon recognises a repeated failure by heading and test name, and a test can
  # move from one part to another.
  local any=""
  while IFS= read -r f; do
    any=yes
    cat "$f"
    echo
  done < <(find "$parts" "$RUNNER_TEMP/gate" -name failures.md -type f -size +0 2>/dev/null | sort)
  [ -n "$any" ] || echo "No check output was captured (a check stopped before it could report)."
}

case "$STATE" in success|failure|error) ;; *) STATE=failure; DESCRIPTION="The verdict could not be worked out" ;; esac

if [ "$STATE" != "success" ]; then
  failure_details | head -c 60000 > "$out/comment.md"
fi
if [ "$REPORT" != "true" ]; then
  echo "Trial run, nothing reported. Verdict: $STATE ($DESCRIPTION)"
  exit 0
fi

gh api -X POST "repos/$PRIVATE_REPO/statuses/$HEAD_SHA" -f state="$STATE" -f context="$CONTEXT" \
  -f description="$DESCRIPTION" -f target_url="$RUN_URL" >/dev/null || exit 1
echo "Reported $STATE for $HEAD_SHA."

if [ "$STATE" != "success" ]; then
  if [ "$PR_NUMBER" != "0" ]; then
    gh pr comment "$PR_NUMBER" --repo "$PRIVATE_REPO" --body-file "$out/comment.md" >/dev/null \
      || echo "::warning::Could not comment on the private PR."
  else
    gh api -X POST "repos/$PRIVATE_REPO/commits/$HEAD_SHA/comments" -F body=@"$out/comment.md" >/dev/null \
      || echo "::warning::Could not comment on the private commit."
  fi
fi
[ "$PR_NUMBER" = "0" ] || publish_screenshots
exit 0
