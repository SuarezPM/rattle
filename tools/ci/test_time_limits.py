# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""A test program that hangs is stopped and named long before the limit of its job."""
import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def par_tests():
    spec = importlib.util.spec_from_file_location("par_tests", ROOT / "antt/tools/par-tests/par_tests.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stand_in(folder, body):
    program = Path(folder, "program")
    program.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
    program.chmod(0o755)
    return {"name": "p:one", "program": str(program), "folder": str(folder)}


class Antt(unittest.TestCase):
    def test_a_test_program_of_antt_that_hangs_is_stopped_and_named(self):
        if os.name == "nt":
            self.skipTest("the stand-in is a shell script")
        tool = par_tests()
        # the second one leaves a process behind that holds the output open
        for body in ("echo started; exec sleep 30", "echo started; sleep 30 & exec sleep 30"):
            with self.subTest(body), tempfile.TemporaryDirectory() as d, mock.patch.object(tool, "TIME_LIMIT", 1):
                began = time.monotonic()
                _, status, said, _ = tool.run_one(stand_in(d, body))
                self.assertLess(time.monotonic() - began, 25)
                self.assertEqual(status, 124)
                self.assertIn("ran longer than 1 s and was stopped", said)
                if "&" not in body:
                    self.assertIn("started", said)

    def test_the_long_unit_tests_have_their_own_limit_also_for_the_ignored_ones(self):
        tool = par_tests()
        seen = []

        class Done:
            returncode = 0

            def communicate(self, timeout):
                seen.append(timeout)
                return b"", None

        with mock.patch.object(tool.subprocess, "Popen", lambda *a, **k: Done()):
            for name in ("antt-elab:antt_elab (unit tests)", "antt-elab:antt_elab (unit tests) --ignored", "antt:omega"):
                tool.run_one({"name": name, "program": "x", "folder": "."})
        self.assertEqual(seen, [5100, 5100, 1800])


class Stack(unittest.TestCase):
    def test_a_test_program_of_stack_that_hangs_is_stopped_and_named(self):
        if os.name == "nt" or not shutil.which("bash") or not shutil.which("timeout"):
            self.skipTest("needs bash and GNU timeout")
        text = (ROOT / "stack/test.sh").read_text(encoding="utf-8")
        part = re.search(r"^program_limit=.*?^run_limited\(\) \{.*?^\}\n", text, re.M | re.S)[0]
        self.assertIn('run_limited "$folder" "$out/$name-tests"', text)
        script = "set -euo pipefail\n" + part + 'run_limited web sleep 10\n'
        began = time.monotonic()
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=25,
                              env={**os.environ, "STACK_PROGRAM_TIMEOUT": "1"})
        self.assertLess(time.monotonic() - began, 25)
        self.assertEqual(done.returncode, 124, done.stderr)
        self.assertIn("the tests of web ran longer than 1 s", done.stderr)


class Workflow(unittest.TestCase):
    def test_the_quick_antt_tests_run_under_a_limit(self):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        job = text[text.index("\n  antt-fast:\n"):text.index("\n  stack-tests:\n")]
        self.assertIn("CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER: timeout --foreground 720\n", job)


if __name__ == "__main__":
    unittest.main()
