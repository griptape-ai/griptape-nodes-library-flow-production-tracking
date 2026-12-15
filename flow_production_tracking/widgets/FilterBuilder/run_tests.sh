#!/bin/sh
# Run test.html in headless Chrome and print its PASS/FAIL lines.
# ES modules don't load from file://, so the folder is served over a local http server for the run.
# Exits non-zero on any FAIL, or when the number of checks isn't EXPECTED.
#
# Usage: sh widgets/FilterBuilder/run_tests.sh      (from anywhere)
# Env:   CHROME=/path/to/chrome   to use another Chrome or Chromium binary

set -u

EXPECTED=39
DIR=$(cd "$(dirname "$0")" && pwd)
CHROME=${CHROME:-"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}

if [ ! -x "$CHROME" ]; then
  echo "FAIL Chrome not found at $CHROME (set CHROME=...)"
  exit 2
fi

TMP=$(mktemp -d)
SERVER_PID=""
cleanup() {
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')
python3 -m http.server "$PORT" --bind 127.0.0.1 --directory "$DIR" >"$TMP/server.log" 2>&1 &
SERVER_PID=$!

# Wait up to ~5 s for the server to answer.
i=0
until curl -fs "http://127.0.0.1:$PORT/test.html" >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -gt 50 ] || ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "FAIL http server did not start on port $PORT"
    cat "$TMP/server.log"
    exit 2
  fi
  sleep 0.1
done

"$CHROME" --headless=new --disable-gpu --no-first-run --no-default-browser-check \
  --user-data-dir="$TMP/profile" --virtual-time-budget=5000 \
  --dump-dom "http://127.0.0.1:$PORT/test.html" >"$TMP/dom.html" 2>"$TMP/chrome.log"

# The results are the text of <pre id="out">, one check per line.
awk '/<pre id="out">/{on=1; sub(/.*<pre id="out">/, "")} on{ if (sub(/<\/pre>.*/, "")) { print; exit } print }' "$TMP/dom.html" \
  | grep -E '^(PASS|FAIL) ' >"$TMP/results.txt"

cat "$TMP/results.txt"
PASSED=$(grep -c '^PASS ' "$TMP/results.txt")
FAILED=$(grep -c '^FAIL ' "$TMP/results.txt")
TOTAL=$((PASSED + FAILED))

if [ "$TOTAL" -eq 0 ]; then
  echo "FAIL no results: test.html did not run (module load error?)"
  tail -n 20 "$TMP/chrome.log"
  exit 1
fi
echo "$PASSED passed, $FAILED failed, $TOTAL of $EXPECTED checks ran"
if [ "$FAILED" -ne 0 ]; then exit 1; fi
if [ "$TOTAL" -ne "$EXPECTED" ]; then
  echo "FAIL expected $EXPECTED checks, got $TOTAL"
  exit 1
fi
exit 0
