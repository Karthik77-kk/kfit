# shellcheck shell=bash
# Sourced by every JARVIS check.  usage: check "<name>" <command...>   (from the JARVIS checkout)
# Output goes to a private log file; the public log only says pass/fail.
mkdir -p "$RUNNER_TEMP/gate/logs"
redact() { sed -e "s#$GITHUB_WORKSPACE#<workspace>#g" -e "s#$RUNNER_TEMP#<tmp>#g"; }
# What failed, wherever it sits in the log. A Flutter run prints a failing test as a
# "::group::❌ <test> (failed)" block (error and stack) long before its last lines, so
# a tail alone never named it, for the owner or for the daemon's fix round, which reads
# this comment. Analyzer errors and warnings can likewise scroll above the tail.
# No output for anything else (pytest's FAILED summary is already at the end).
failed_parts() {
  awk '
    function flush(   i) {
      out[++no] = title
      if (nb <= 50) { for (i = 1; i <= nb; i++) out[++no] = b[i] }
      else {
        for (i = 1; i <= 5; i++) out[++no] = b[i]
        out[++no] = "[... " (nb - 50) " lines cut ...]"
        for (i = nb - 44; i <= nb; i++) out[++no] = b[i]
      }
      inb = 0; nb = 0
    }
    /^::group::❌/ { if (inb) flush(); inb = 1; nb = 0; title = substr($0, 10); names[++nn] = title; next }
    inb && /^::endgroup::/ { flush(); next }
    inb { b[++nb] = $0; next }
    /^❌ / { names[++nn] = $0; next }
    /^ *(error|warning) (•|-) / { an[++na] = $0 }
    END {
      if (inb) flush()
      if (nn) {
        print "Failing tests (" nn "):"
        for (i = 1; i <= nn && i <= 40; i++) print "  " names[i]
        if (nn > 40) print "  [... " (nn - 40) " more]"
      }
      if (no) {
        print ""
        for (i = 1; i <= no && i <= 120; i++) print out[i]
        if (no > 120) print "[... more failure output cut]"
      }
      if (na) {
        if (nn) print ""
        print "Analyzer errors and warnings (" na "):"
        for (i = 1; i <= na && i <= 40; i++) print an[i]
        if (na > 40) print "[... " (na - 40) " more]"
      }
    }' "$1"
}
check() {
  local name="$1"; shift
  local slug; slug=$(echo "$name" | tr -c 'A-Za-z0-9' '_')
  local log="$RUNNER_TEMP/gate/logs/${slug}.log"
  if "$@" >"$log" 2>&1; then
    echo "✅ $name"
  else
    local rc=$?
    echo "❌ $name (exit $rc) — details posted on the private PR"
    local parts; parts=$(failed_parts "$log" | redact)
    {
      echo "### ❌ $name (exit $rc)"
      if [ -n "$parts" ]; then
        echo '```'
        printf '%s\n' "$parts"
        echo '```'
        echo "Last lines of the output:"
        echo '```'
        tail -n 40 "$log" | redact
        echo '```'
      else
        echo '```'
        tail -n 120 "$log" | redact
        echo '```'
      fi
    } >> "$RUNNER_TEMP/gate/failures.md"
    return $rc
  fi
}
