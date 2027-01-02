#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Which tests Bazel may try a second time, and which of them needed it.

Only the tests in tools/ci/flaky_tests.txt get a second try; every other test that fails once is a failure. A run in which a
listed test passed only on the second try says so in the step summary, green or not. bazel_select.py and remote.py use this,
from the base of the change: a pull request cannot add its own test to the list and have it retried in the same run.
"""
import json
import re
from pathlib import Path

LIST = Path(__file__).resolve().parent / "flaky_tests.txt"
LINE = re.compile(r"(//[\w./+-]*:[\w./+-]+)\s+#\s*(\S.*)")
MOST = 10  # the list stays short: a test that needs more company than this needs mending


def labels(path=LIST):
    """The labels of the list. A line that is neither a comment nor `//package:test  # why` is an error."""
    found = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        m = LINE.fullmatch(line.rstrip())
        if not m:
            raise ValueError(f"{path}:{n}: want `//package:test  # why it may be tried again`")
        found.append(m.group(1))
    if len(found) > MOST:
        raise ValueError(f"{path}: {len(found)} tests, more than {MOST}")
    return found


def flags(path=LIST):
    """One try for every test, two for the listed ones. Bazel takes the last `--flaky_test_attempts` whose filter matches."""
    listed = labels(path)
    out = ["--flaky_test_attempts=1"]
    if listed:
        # the filter is a list of regular expressions, searched in `@@//package:test`
        out.append("--flaky_test_attempts=" + ",".join(re.escape(l) + "$" for l in listed) + "@2")
    return out


def second_tries(bep_files):
    """The labels that the build event files call FLAKY: they failed and then passed."""
    found = set()
    for path in bep_files:
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
                if event["testSummary"]["overallStatus"] == "FLAKY":
                    found.add(event["id"]["testSummary"]["label"])
            except (ValueError, KeyError, TypeError):
                continue
    return sorted(found)


def note(found):
    return "**Passed only on a second try:** " + ", ".join(f"`{l}`" for l in found) + " (tools/ci/flaky_tests.txt)."
