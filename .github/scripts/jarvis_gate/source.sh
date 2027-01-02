#!/usr/bin/env bash
# Puts one commit of the private repository into ./jarvis, and says nothing about it.
#   source.sh            the commit alone
#   source.sh history    with its history, the PR's base and main
#
# Not actions/checkout: it writes the commit's title and every branch name to this public log.
# The token travels in a header of the fetch only. Nothing is left in .git/config, where the
# PR's own code could find it.
set -uo pipefail
auth=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)
fetch() {
  local wait
  for wait in 3 10 20 end; do
    git -c http.https://github.com/.extraheader="AUTHORIZATION: basic $auth" \
      fetch -q --no-tags "$@" >/dev/null 2>&1 && return 0
    [ "$wait" = end ] || sleep "$wait"
  done
  echo "::error::The private source could not be fetched."
  return 1
}
git init -q jarvis && cd jarvis || exit 1
git remote add origin "${SOURCE_URL:-https://github.com/$PRIVATE_REPO.git}"
if [ "${1:-}" = "history" ]; then
  fetch origin "$HEAD_SHA" "$BASE_SHA" +refs/heads/main:refs/remotes/origin/main || exit 1
else
  fetch --depth=1 origin "$HEAD_SHA" || exit 1
fi
git -c advice.detachedHead=false checkout -q --detach "$HEAD_SHA" >/dev/null 2>&1 || {
  echo "::error::The private source could not be checked out."; exit 1; }
echo "Got the commit."
