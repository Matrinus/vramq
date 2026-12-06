"""Child process for runner tests: sleep, log timing, exit with a given code."""

import os
import sys
import time


def main() -> int:
    seconds = float(sys.argv[1])
    code = int(sys.argv[2])
    log = os.environ.get("BUSY_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"+{time.time()}\n")
    time.sleep(seconds)
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"-{time.time()}\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
