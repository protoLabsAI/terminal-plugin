"""Run inside a fresh POSIX terminal. Measures parser response, not display latency."""

import json
import os
import select
import statistics
import sys
import termios
import time
import tty
from pathlib import Path


def probe(payload=b""):
    start = time.perf_counter()
    pending = memoryview(payload + b"\x1b[6n")
    while pending:
        pending = pending[os.write(1, pending) :]
    response = b""
    while not response.endswith(b"R"):
        if not select.select([0], [], [], 10)[0]:
            raise TimeoutError("No cursor position report")
        block = os.read(0, 64)
        if not block:
            raise EOFError("Terminal closed")
        response += block
        if len(response) > 64 or not b"\x1b[".startswith(response[:2]):
            raise ValueError("Unexpected input during probe")
    return (time.perf_counter() - start) * 1000


def measure():
    mode = termios.tcgetattr(0)
    try:
        tty.setraw(0)
        probe()
        samples = sorted(probe() for _ in range(100))
        results = dict(
            size=os.get_terminal_size(), p50_ms=round(statistics.median(samples), 3), p95_ms=round(samples[94], 3)
        )
        for label, line in [
            ("plain", b"0123456789abcdef" * 4 + b"\r\n"),
            ("ansi", b"\x1b[32m" + "build succeeded ✓  测试 ".encode() + b"\x1b[0m" + b"." * 28 + b"\r\n"),
        ]:
            payload = line * ((4 * 1024 * 1024) // len(line))
            results[label + "_MiB_s"] = [round(len(payload) / 1048576 * 1000 / probe(payload), 2) for _ in range(3)]
        return results
    finally:
        termios.tcsetattr(0, termios.TCSANOW, mode)


if __name__ == "__main__":
    report = json.dumps(measure())
    print(report, flush=True)
    if len(sys.argv) > 1:
        try:
            with Path(sys.argv[1]).open("x") as f:
                f.write(report)
        except OSError as exc:
            sys.exit(f"Results printed above. Could not save report: {exc}")
