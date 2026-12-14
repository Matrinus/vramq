#!/usr/bin/env bash
# Deterministic demo of the admission gate: no GPU, no network, no long sleeps.
# Uses a fake 16 GB card and a temporary VRAMQ_HOME unless one is already set.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export VRAMQ_FAKE_GPU="16000,16000"

if [ -z "${VRAMQ_HOME:-}" ]; then
  VRAMQ_HOME="$(mktemp -d "${TMPDIR:-/tmp}/vramq-demo.XXXXXX")"
  trap 'rm -rf "$VRAMQ_HOME"' EXIT
fi
export VRAMQ_HOME
mkdir -p "$VRAMQ_HOME"

vramq() { "$PYTHON" -m vramq.cli "$@"; }
fail() { echo "demo FAILED: $*" >&2; exit 1; }

# Print "<reservations> <waiters>" from one read of the state file.
entries() {
  "$PYTHON" - <<'PY'
import json
import os
import pathlib

path = pathlib.Path(os.environ["VRAMQ_HOME"]) / "state.json"
try:
    doc = json.loads(path.read_text(encoding="utf-8"))
except (OSError, ValueError):
    doc = {}
print(len(doc.get("reservations", {})), len(doc.get("waiters", {})))
PY
}

# ---------------------------------------------------------------- 1. empty state
echo "step 1: status on an empty state"
out="$(vramq status)" || fail "status exited $?"
printf '%s\n' "$out"
case "$out" in
  *"no reservations"*) ;;
  *) fail "empty state does not say 'no reservations'" ;;
esac
case "$out" in
  *"available: 16000 MB"*) ;;
  *) fail "empty state does not report the whole card as available" ;;
esac

# ------------------------------------------------------------- 2. 9G fits, dry run
echo "step 2: run --vram 9G --dry-run"
out="$(vramq run --vram 9G --dry-run)" || fail "dry run of 9G exited $?"
printf '%s\n' "$out"
case "$out" in
  run:*) ;;
  *) fail "9G on a free 16G card is not admitted" ;;
esac

# --------------------------------------------------------- 3. 99999 never fits
echo "step 3: run --vram 99999 --dry-run"
out="$(vramq run --vram 99999 --dry-run)"
code=$?
printf '%s\n' "$out"
[ "$code" -eq 6 ] || fail "a 99999 MB request exited $code, expected 6"
case "$out" in
  reject:*) ;;
  *) fail "a 99999 MB request was not rejected" ;;
esac

# ------------------------------------------- 4. 12G and 8G on a 16G card, serially
echo "step 4: two jobs, 12G and 8G, on a 16G card"
vramq run --vram 12G --poll-interval 0.1 -- \
  "$PYTHON" -c 'import time; time.sleep(0.8)' &
big=$!
tries=0
while :; do
  read -r busy_holders _others <<<"$(entries)"
  [ "$busy_holders" -ge 1 ] && break
  tries=$((tries + 1))
  [ "$tries" -lt 200 ] || fail "the 12G job never took a reservation"
  sleep 0.05
done

vramq run --vram 8G --poll-interval 0.1 -- \
  "$PYTHON" -c 'import time; time.sleep(0.1)' &
small=$!
tries=0
while :; do
  read -r holders waiting <<<"$(entries)"
  [ "$holders" -ge 1 ] && [ "$waiting" -ge 1 ] && break
  tries=$((tries + 1))
  [ "$tries" -lt 200 ] || fail "the 8G job did not queue behind the 12G job"
  sleep 0.05
done
echo "the 8G job queued while the 12G job held the card"

wait "$big"
big_code=$?
wait "$small"
small_code=$?
echo "exit codes: 12G job $big_code, 8G job $small_code"
[ "$big_code" -eq 0 ] || fail "the 12G job exited $big_code"
[ "$small_code" -eq 0 ] || fail "the 8G job exited $small_code"

# ------------------------------------------------------------ 5. nothing left over
echo "step 5: status after both jobs"
out="$(vramq status)" || fail "status exited $?"
printf '%s\n' "$out"
case "$out" in
  *"no reservations"*) ;;
  *) fail "a reservation survived both jobs" ;;
esac
case "$out" in
  *"no waiters"*) ;;
  *) fail "a waiter survived both jobs" ;;
esac

echo "all 5 steps behaved as expected"
exit 0
