#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Instructions that the benchmark programs run, counted by valgrind's cachegrind: it needs no hardware counter and no privilege.

A runner that others share gives times that scatter; these counts barely move. nightly.py keeps them beside its times and names
every program whose count is more than LIMIT percent above the night it compares with. Naming is all: a jump fails no night.
Only the programs are counted. A build under valgrind would take hours.
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

REFS = re.compile(r"I\s+refs:\s+([0-9,]+)")
LIMIT = 2.0
SECONDS = 600     # for one program: valgrind runs it many times slower, and six of these still end within the job's limit


def count(suite, root, runner=subprocess.run):
    """{name: instructions, or the reason why there is no count} for the programs of a loaded suite."""
    counted = {}
    for name, entry in sorted(suite["programs"].items()):
        with tempfile.TemporaryDirectory(prefix="bench-") as scratch:
            log = Path(scratch) / "cachegrind.log"
            command = ["valgrind", "--tool=cachegrind", "--cache-sim=no", "--cachegrind-out-file=/dev/null",
                       f"--log-file={log}", *entry["cmd"]]
            try:
                done = runner(command, cwd=str(Path(root) / entry["cwd"]), env={**os.environ, "LC_ALL": "C", **entry.get("env", {})},
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=SECONDS)
            except (OSError, subprocess.TimeoutExpired) as error:
                counted[name] = type(error).__name__
                continue
            said = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        found = REFS.search(said)
        if done.returncode or not found:
            counted[name] = f"status {done.returncode}, {'a count' if found else 'no count'}"
        else:
            counted[name] = int(found[1].replace(",", ""))
    return counted


def jumps(before, now, limit=LIMIT):
    """[(name, percent)] for the counts that are more than `limit` percent above those before."""
    out = []
    for name, value in sorted(now.items()):
        old = before.get(name)
        if isinstance(value, int) and isinstance(old, int) and old and 100.0 * (value - old) / old > limit:
            out.append((name, 100.0 * (value - old) / old))
    return out


def render(before, now):
    lines = ["", "### Instructions (cachegrind, programs only)", "", "| program | before | now | change |", "|---|---|---|---|"]
    for name, value in sorted(now.items()):
        old = before.get(name)
        known = isinstance(value, int) and isinstance(old, int) and old
        change = "%+.2f%%" % (100.0 * (value - old) / old) if known else "-"
        lines.append("| `%s` | %s | %s | %s |" % (name, f"{old:,}" if isinstance(old, int) else "-",
                                                  f"{value:,}" if isinstance(value, int) else f"not counted: {value}", change))
    up = jumps(before, now)
    if up:
        lines += ["", f"**More than {LIMIT:g}% more instructions:** " + ", ".join(f"`{name}` {percent:+.1f}%" for name, percent in up)]
    return "\n".join(lines) + "\n"
