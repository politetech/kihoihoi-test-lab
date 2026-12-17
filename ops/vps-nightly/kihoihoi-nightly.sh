#!/usr/bin/env bash
# Sends the `nightly` repository dispatch that starts the full Android Detox run (detox-android.yml).
# Runs from kihoihoi-nightly.timer at 02:00 Asia/Ho_Chi_Minh. The token is a fine-grained personal
# access token for politetech/kihoihoi-test-lab only (Contents: read and write), read from a 0600 file
# and passed to curl on stdin, never on the command line.
set -euo pipefail
REPO=politetech/kihoihoi-test-lab
TOKEN_FILE=${KIHOIHOI_NIGHTLY_TOKEN_FILE:-$HOME/.config/kihoihoi-nightly.token}
[ -r "$TOKEN_FILE" ] || { echo "missing $TOKEN_FILE" >&2; exit 1; }
perm=$(stat -c %a "$TOKEN_FILE")
[ "$perm" = 600 ] || [ "$perm" = 400 ] || { echo "$TOKEN_FILE must be mode 600" >&2; exit 1; }
for try in 1 2 3; do
  code=$( { printf 'header = "Authorization: Bearer %s"\n' "$(tr -d '\r\n' < "$TOKEN_FILE")"; } \
    | curl -sS -o /dev/null -w '%{http_code}' -K - -X POST \
        -H 'Accept: application/vnd.github+json' -H 'X-GitHub-Api-Version: 2022-11-28' \
        "https://api.github.com/repos/$REPO/dispatches" -d '{"event_type":"nightly"}' ) || code=000
  if [ "$code" = 204 ]; then echo "nightly dispatch sent (try $try)"; exit 0; fi
  echo "nightly dispatch failed: HTTP $code (try $try)" >&2
  case "$code" in 401|403|404|422) exit 1 ;; esac
  sleep $(( 60 * try ))
done
exit 1
