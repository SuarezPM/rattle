# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""The instruction counts of the nightly benchmark (tools/bench/instructions.py)."""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/bench"))
import instructions as I  # noqa: E402
import nightly as N  # noqa: E402

SUITE = {"programs": {"one": {"cmd": ["build/one", "x"], "cwd": "rattle", "env": {}}}}


def valgrind(counts, status=0):
    """A stand-in for subprocess.run that writes the log as cachegrind does."""
    def run(command, **kw):
        run.calls.append((command, kw["cwd"]))
        log = next(a for a in command if a.startswith("--log-file=")).split("=", 1)[1]
        Path(log).write_text(f"==7== \n==7== I   refs:      {counts[0]:,}\n", encoding="utf-8")
        return types.SimpleNamespace(returncode=status)
    run.calls = []
    return run


class Counts(unittest.TestCase):
    def test_each_program_runs_under_cachegrind_in_its_folder(self):
        run = valgrind([1234567])
        self.assertEqual(I.count(SUITE, "/repo", run), {"one": 1234567})
        command, cwd = run.calls[0]
        self.assertEqual(command[:4], ["valgrind", "--tool=cachegrind", "--cache-sim=no", "--cachegrind-out-file=/dev/null"])
        self.assertEqual(command[-2:], ["build/one", "x"])
        self.assertEqual(Path(cwd), Path("/repo") / "rattle")

    def test_a_program_that_fails_has_a_reason_and_no_count(self):
        self.assertIsInstance(I.count(SUITE, ".", valgrind([5], status=132))["one"], str)

        def missing(*a, **k):
            raise FileNotFoundError("valgrind")

        self.assertEqual(I.count(SUITE, ".", missing), {"one": "FileNotFoundError"})

    def test_a_jump_above_two_percent_is_named_and_a_smaller_one_is_not(self):
        before = {"up": 1000, "little": 1000, "down": 1000, "gone": "status 1, no count"}
        now = {"up": 1030, "little": 1019, "down": 500, "gone": 7, "new": 3}
        self.assertEqual([name for name, _ in I.jumps(before, now)], ["up"])
        said = I.render(before, now)
        self.assertIn("**More than 2% more instructions:** `up` +3.0%", said)
        self.assertIn("| `down` | 1,000 | 500 | -50.00% |", said)


class Night(unittest.TestCase):
    def night(self, folder, count, have=True):
        night, baseline = Path(folder, "night.json"), Path(folder, "baseline.json")
        night.write_text(json.dumps({"commit": "c"}), encoding="utf-8")
        args = types.SimpleNamespace(suite="s", root=".")
        out = io.StringIO()
        with mock.patch.object(N.M, "load_suite", lambda path: SUITE), mock.patch.object(N.I.subprocess, "run", valgrind([count])), \
                mock.patch.object(N.I.count, "__defaults__", (valgrind([count]),)):
            said = N.count_instructions(args, night, baseline, out, lambda name: name if have else None)
        return night, baseline, said, out.getvalue()

    def test_a_night_keeps_the_counts_for_the_next_one(self):
        with tempfile.TemporaryDirectory() as d:
            night, baseline, said, _ = self.night(d, 1000)
            self.assertEqual(json.loads(night.read_text(encoding="utf-8"))["valgrind"], {"one": 1000})
            baseline.write_bytes(night.read_bytes())
            _, _, said, printed = self.night(d, 1100)
            self.assertIn("`one` +10.0%", said)
            self.assertIn("::warning::one runs 10.0% more instructions", printed)

    def test_without_valgrind_it_says_so_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            night, _, said, printed = self.night(d, 1, have=False)
            self.assertIn("not counted", said)
            self.assertIn("::warning::", printed)
            self.assertNotIn("valgrind", json.loads(night.read_text(encoding="utf-8")))

    def test_the_workflow_asks_for_them(self):
        text = (ROOT / ".github/workflows/nightly-bench.yml").read_text(encoding="utf-8")
        self.assertIn("--instructions \\\n", text)
        self.assertIn("install -q -y --no-install-recommends valgrind", text)


if __name__ == "__main__":
    unittest.main()
