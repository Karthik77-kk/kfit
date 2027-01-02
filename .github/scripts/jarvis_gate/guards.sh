#!/usr/bin/env bash
# Secrets, keystores, fake production strings and hand-off notes. Run from the JARVIS checkout;
# BASE_SHA and HEAD_SHA say what the pull request changes.
. "$(dirname "$0")/check.sh"
PATTERN='hf_[A-Za-z0-9]{30}|ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
# Each guard collects its hits into a variable first, so the result never
# depends on pipefail or on grep's exit code for folders that don't exist.
existing_dirs() { for d in "$@"; do [ -d "$d" ] && echo "$d"; done; }
secret_scan() {
  local dirs hits
  dirs=$(existing_dirs core apps android .github service)
  [ -z "$dirs" ] && return 0
  # shellcheck disable=SC2086
  # Line-level, so a line marked "gate-allow-token" (test fixtures) is exempt
  # without exempting the whole file. Only file:line is printed, never the value.
  hits=$(grep -rEn "$PATTERN" $dirs 2>/dev/null \
           | grep -v -e 'google-services.json' -e 'firebase_options.dart' -e 'gate-allow-token' \
           | cut -d: -f1,2 || true)
  [ -z "$hits" ] && return 0
  echo "Possible hardcoded credentials at:"; echo "$hits"; return 1
}
keystore_guard() {
  local hits
  hits=$(git ls-files | grep -E '\.(jks|keystore|p12|pfx)$' || true)
  [ -z "$hits" ] && return 0
  echo "Keystore files are tracked:"; echo "$hits"; return 1
}
reality_gate() {
  local dirs hits
  dirs=$(existing_dirs apps/mobile/lib core/src)
  [ -z "$dirs" ] && return 0
  # shellcheck disable=SC2086
  hits=$(grep -rEl 'sample-token|Simulated Verification|active-session-token|authenticated-user@gmail\.com|mockStateStore|Simulate action execution' \
           $dirs 2>/dev/null || true)
  [ -z "$hits" ] && return 0
  echo "Fake production simulation strings in:"; echo "$hits"; return 1
}
handoff_guard() {
  # .jarvis/ holds a task's local hand-off notes (summary.md, plan.md): gitignored and
  # never committed; the write-up goes in the PR body (record 0371). A commit built
  # through the GitHub API ignores .gitignore: #504 added .jarvis/summary.md back to
  # main that way, and then every PR that edits the note conflicts with every other.
  # Only a note this PR ADDS fails. An older PR that edits the copy it inherited is
  # cleaned up when main is merged into it (the doc-conflict fix drops ignored notes).
  local hits
  hits=$(git diff --name-only --diff-filter=A "$BASE_SHA...$HEAD_SHA" -- .jarvis/ || true)
  [ -z "$hits" ] && return 0
  echo "This PR adds hand-off notes, which stay out of git (record 0371):"; echo "$hits"
  echo "Remove them from the branch (git rm --cached <file>), or leave .jarvis/ out of an API commit."
  echo "The write-up belongs in the PR description; the daemon also keeps docs/summaries/<task id>.md."
  return 1
}
rc=0
check "Secret scan" secret_scan || rc=1
check "Keystore guard" keystore_guard || rc=1
check "Reality gate" reality_gate || rc=1
check "Hand-off notes stay out of git" handoff_guard || rc=1
exit $rc
