# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""flaky.py: only listed tests are tried again, and a second try is said."""
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bazel_select as B  # noqa: E402
import flaky as F  # noqa: E402
import remote as R  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def event(label, status):
    return json.dumps({"id": {"testSummary": {"label": label}}, "testSummary": {"overallStatus": status}})


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.list = Path(self.tmp.name) / "list.txt"

    def write(self, text):
        self.list.write_text(text, encoding="utf-8")
        return self.list


class List(Case):
    def test_with_an_empty_list_every_test_has_one_try(self):
        self.assertEqual(F.flags(self.write("# none\n\n")), ["--flaky_test_attempts=1"])

    def test_only_the_listed_tests_have_two_and_their_flag_comes_last(self):
        got = F.flags(self.write("//tests/a:x_test  # a clock\n//tests/b.c:y_test # a port\n"))
        self.assertEqual(got[0], "--flaky_test_attempts=1")
        pattern, attempts = got[1].removeprefix("--flaky_test_attempts=").split("@")
        self.assertEqual(attempts, "2")
        found = lambda label: any(re.search(p, label) for p in pattern.split(","))  # noqa: E731
        self.assertTrue(found("@@//tests/a:x_test"))
        self.assertTrue(found("@@//tests/b.c:y_test"))
        for other in ("@@//tests/a:x_test_2", "@@//tests/bXc:y_test", "@@//tests/a:other_test"):
            self.assertFalse(found(other), other)

    def test_a_line_without_a_reason_or_with_a_pattern_is_refused(self):
        for line in ("//tests/a:x_test\n", "//tests/a:x_test #\n", "//tests/...  # all\n", "//tests/a:.*  # all\n", "tests/a:x  # no //\n"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                F.labels(self.write(line))

    def test_the_list_stays_short(self):
        with self.assertRaises(ValueError):
            F.labels(self.write("".join(f"//t:{n}_test  # why\n" for n in range(F.MOST + 1))))

    def test_every_listed_test_is_in_a_package_of_rattle(self):
        for label in F.labels():
            package = label[2:].split(":")[0]
            self.assertTrue(any((ROOT / "rattle" / package / name).is_file() for name in ("BUILD", "BUILD.bazel")), label)

    def test_the_commands_of_both_runners_take_the_flags_of_the_list(self):
        for flags in (B.TEST_FLAGS, R.TEST_FLAGS):
            self.assertEqual([f for f in flags if f.startswith("--flaky_test_attempts")], F.flags())


class Said(Case):
    def test_only_a_test_that_passed_on_a_second_try_is_named(self):
        self.write("\n".join([event("//a:once", "PASSED"), event("//a:twice", "FLAKY"), event("//a:never", "FAILED"), '{"id": {}}', "{cut"]))
        self.assertEqual(F.second_tries([self.list, Path(self.tmp.name) / "gone"]), ["//a:twice"])

    def test_a_green_shard_says_so_in_the_summary(self):
        summary = Path(self.tmp.name) / "summary.md"
        shards = {"proofs": [], "tests": [{"ws": "rattle", "labels": ["//a:twice"], "seconds": 5}]}

        def bazel(cmd, cwd):
            bep = next(f.split("=", 1)[1] for f in cmd if f.startswith("--build_event_json_file="))
            Path(bep).write_text(event("//a:twice", "FLAKY") + "\n", encoding="utf-8")
            return 0

        with contextlib.redirect_stdout(io.StringIO()):
            status = B.run_shard(shards, "tests", 1, self.tmp.name, runner=bazel, free=lambda p: 100.0, summary=str(summary))
        self.assertEqual(status, 0)
        self.assertIn("**Passed only on a second try:** `//a:twice`", summary.read_text(encoding="utf-8"))

    def test_the_remote_run_reads_the_summary_line_of_bazel(self):
        text = "//a:once    PASSED in 1.0s\n//a:twice    FLAKY, failed in 1 out of 2 in 3.0s\n  FLAKY: //a:log (Summary)\n"
        self.assertEqual(R.FLAKY.findall(text), ["//a:twice"])


if __name__ == "__main__":
    unittest.main()
