# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""nightly.yml, the job `compat`, and compat_night.py: a program that no longer passes is named, and a night without a verdict is red and says why."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NIGHT = ROOT / ".github/workflows/nightly.yml"
spec = importlib.util.spec_from_file_location("compat_night", ROOT / "tools/ci/compat_night.py")
night = importlib.util.module_from_spec(spec)
spec.loader.exec_module(night)

PASSES = {"build": "ok", "prove": "proved", "axioms": [], "run": {"status": 0, "stdout": "1\n"}, "reject0": "refused",
          "items": {"a": 1}, "source": "s"}


def job(name):
    """The text of one job, without the comments."""
    text = NIGHT.read_text(encoding="utf-8")
    body = text[text.index(f"\n  {name}:\n") + 1:]
    end = re.search(r"(?m)^  [A-Za-z0-9_-]+:\n", body[len(f"  {name}:\n"):])
    body = body[:len(f"  {name}:\n") + end.start()] if end else body
    return "".join(line for line in body.splitlines(True) if not line.lstrip().startswith("#"))


class Judge(unittest.TestCase):
    def play(self, results, records=("one", "two")):
        """-> (exit status, what was said) for the results of a corpus of the programs `one` and `two`."""
        with tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp)
            (corpus / "expected").mkdir()
            programs = [{"name": name} for name in ("one", "two")]
            (corpus / "programs.json").write_text(json.dumps({"programs": programs}), encoding="utf-8")
            for name in records:
                (corpus / "expected" / (name + ".json")).write_text(json.dumps(PASSES), encoding="utf-8")
            if results is not None:
                (corpus / "results.json").write_text(json.dumps(results), encoding="utf-8")
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                status = night.main(["--results", str(corpus / "results.json"), "--corpus", str(corpus),
                                     "--summary", str(corpus / "summary")])
            errors = [line for line in said.getvalue().splitlines(True) if line.startswith("::error::")]
            rest = "".join(line for line in said.getvalue().splitlines(True) if line not in errors)
            self.assertEqual((corpus / "summary").read_text(encoding="utf-8"), rest)
            self.assertEqual(len(errors), 1 if status else 0, said.getvalue())
            return status, said.getvalue()

    def results(self, goal="", changes=(), **two):
        return {"one": {"seen": PASSES, "changes": []},
                "two": {"seen": dict(PASSES, **two), "changes": list(changes), "goal": goal}}

    def test_programs_that_pass_are_green(self):
        status, said = self.play(self.results())
        self.assertEqual(status, 0, said)
        self.assertIn("All 2 build, run and prove as recorded.", said)

    def test_a_program_that_no_longer_proves_is_reported_with_its_first_open_goal(self):
        status, said = self.play(self.results(prove="not proved: error: x", goal="src/main.rt:15  the-goal : P"))
        self.assertEqual(status, 1, said)
        self.assertIn("1 of 2 no longer pass", said)
        self.assertIn("::error::no longer pass: two\n", said)
        self.assertNotIn("not run:", said)
        self.assertIn("- `two`: prove: ", said)
        self.assertIn("first open goal: `src/main.rt:15  the-goal : P`", said)
        self.assertNotIn("`one`", said)
        status, said = self.play(self.results(prove="not proved: error: x", run={"status": 1}, axioms=None))
        self.assertIn('- `two`: prove: "not proved: error: x"; also differs: run, axioms', said)

    def test_each_other_way_of_not_passing_is_red(self):
        for key, value in (("build", "refused: error"), ("run", {"status": 1, "stdout": ""}), ("axioms", ["axiom a"]),
                           ("reject0", "PROVED a wrong variant"), ("proved_run", "no executable"), ("missing", "no folder x"),
                           ("test", {"status": 1})):
            with self.subTest(key=key):
                status, said = self.play(self.results(**{key: value}))
                self.assertEqual(status, 1, said)
                self.assertIn(f"- `two`: {key}: ", said)
                if key == "reject0":
                    # the log is public: that a wrong program was proved is said, what was said about it is not
                    self.assertNotIn("PROVED", said)

    def test_a_clause_that_reads_differently_is_listed_and_not_red(self):
        status, said = self.play(self.results(changes=["STATEMENTS changed"], items={"a": 2}))
        self.assertEqual(status, 0, said)
        self.assertIn("to be read", said)
        self.assertIn("`two`", said)

    def test_a_program_without_a_result_or_a_record_does_not_pass(self):
        status, said = self.play({"one": {"seen": PASSES, "changes": []}})
        self.assertEqual(status, 1, said)
        self.assertIn("`two`: no result", said)
        status, said = self.play(self.results(), records=("one",))
        self.assertEqual(status, 1, said)
        self.assertIn("`two`: no record", said)

    def test_without_results_it_says_that_nothing_was_judged(self):
        status, said = self.play(None)
        self.assertEqual(status, 2, said)
        self.assertIn("::error::not run: compatibility.py left no results", said)
        self.assertNotIn("no longer pass", said)


class Added(unittest.TestCase):
    """The programs that the tree has added to the release's set."""

    def corpus(self, folder, *names):
        folder.mkdir()
        (folder / "expected").mkdir()
        (folder / "programs.json").write_text(json.dumps({"programs": [{"name": name} for name in names]}), encoding="utf-8")
        for name in names:
            (folder / "expected" / (name + ".json")).write_text(json.dumps(PASSES), encoding="utf-8")
        return folder

    def test_only_they_are_listed_and_judged(self):
        with tempfile.TemporaryDirectory() as tmp:
            released, tree = self.corpus(Path(tmp, "old"), "one"), self.corpus(Path(tmp, "new"), "one", "two")
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertEqual(night.main(["--corpus", str(tree), "--not-in", str(released), "--list"]), 0)
            self.assertEqual(said.getvalue(), "two\n")
            self.assertEqual(night.judge({"two": {"seen": PASSES}}, tree, released), ([], [], 1))


class Fixes(unittest.TestCase):
    def test_the_one_wrong_record_of_the_release_is_read_as_the_release_behaves_and_no_other(self):
        run = {"status": 0, "stdout": "changed: 0 }\nchanged: 0 }\n"}
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp, "r.json")
            record.write_text(json.dumps({"run": run}), encoding="utf-8")
            self.assertEqual(night.record_of("web-service", record)["run"]["stdout"], "changed: 0, id: None }\n" * 2)
            self.assertEqual(night.record_of("another", record)["run"], run)


class Steps(unittest.TestCase):
    """The step that runs the programs, with stand-ins for docker and zstd: each part alone makes it red."""

    def run_step(self, failing="", added=""):
        if os.name == "nt" or not shutil.which("bash"):
            self.skipTest("bash is not installed")
        body = job("compat")
        part = body[body.index("name: Old programs, and the known faults\n"):]
        script = textwrap.dedent(re.search(r"        run: \|\n((?:          .*\n|\n)+)", part).group(1))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_ = tmp / "bin"
            bin_.mkdir()
            stubs = {"docker": '#!/bin/sh\necho "$*" >> "$LOG"\ncase "$*" in *"$FAILING"*) [ -z "$FAILING" ] || exit 1;; esac\n',
                     "zstd": "#!/bin/sh\nexit 0\n", "tar": '#!/bin/sh\nmkdir -p "$RUNNER_TEMP/package/rattle-x86_64-linux"\n',
                     "python3": '#!/bin/sh\ncase "$*" in *--list*) echo "$ADDED";; esac\n'}
            for name, text in stubs.items():
                (bin_ / name).write_text(text, encoding="utf-8", newline="\n")
                (bin_ / name).chmod(0o755)
            if added:
                (tmp / "rattle/tests/compatibility").mkdir(parents=True)
                (tmp / "rattle/tests/compatibility/programs.json").write_text("{}", encoding="utf-8")
            (tmp / "compat-kit").mkdir()
            (tmp / "compat-kit/kit.tar.zst").write_bytes(b"k")
            (tmp / "antt").mkdir()
            (tmp / "antt/antt").write_bytes(b"a")
            env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(tmp), "GITHUB_WORKSPACE": str(tmp),
                   "GITHUB_STEP_SUMMARY": str(tmp / "summary"), "IMAGE": "i", "SHA256": hashlib.sha256(b"k").hexdigest(),
                   "LOG": str(tmp / "log"), "FAILING": failing, "ADDED": added}
            done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp, env=env, capture_output=True, text=True, timeout=60)
            return done.returncode, (tmp / "log").read_text(encoding="utf-8"), done.stdout + done.stderr

    def test_what_the_tree_has_added_is_read_from_the_tree_and_the_rest_from_the_release(self):
        status, ran, said = self.run_step(added="new-one")
        self.assertEqual(status, 0, said)
        calls = [line.split() for line in ran.splitlines() if "compatibility.py" in line]
        self.assertEqual(len(calls), 2, ran)
        # compatibility.py takes the last of two --sources
        self.assertEqual([[w[i + 1] for i, x in enumerate(w) if x == "--sources"][-1] for w in calls], ["/work/released", "/work"])
        self.assertIn("new-one", calls[1])

    def test_everything_runs_and_is_green(self):
        status, ran, said = self.run_step()
        self.assertEqual(status, 0, said)
        for part in ("compatibility.py", "test_each_program_tests_proves_and_prints", "known_faults/check.py"):
            self.assertIn(part, ran)
        self.assertIn("--network none", ran)

    def test_an_old_program_or_a_known_fault_that_changed_is_red_and_the_rest_still_runs(self):
        for failing in ("examples/programs", "known_faults"):
            with self.subTest(failing):
                status, ran, said = self.run_step(failing)
                self.assertEqual(status, 1, said)
                self.assertIn("known_faults/check.py", ran)


class Job(unittest.TestCase):
    def setUp(self):
        self.job = job("compat")

    def test_it_takes_what_the_night_built_and_builds_nothing(self):
        self.assertIn("needs: [changed, compiler, kit, prove-kit]", self.job)
        self.assertIn("name: prove-kit\n", self.job)
        self.assertIn("name: rattle-antt\n", self.job)
        self.assertNotRegex(self.job, r"cargo build|bazel|\./bootstrap|actions/cache")
        self.assertIn("name: rattle-antt\n          path: rattle/build/cargo/release/antt\n", job("compiler"))

    def test_it_can_only_read_and_has_a_limit(self):
        self.assertIn("    permissions:\n      contents: read\n    env:", self.job)
        self.assertIn("    timeout-minutes: 90\n", self.job)
        self.assertNotIn("secrets.", self.job)
        self.assertIn("docker run --rm --cap-drop ALL --network none --security-opt no-new-privileges", self.job)

    def test_the_report_waits_for_it(self):
        needs = re.search(r"needs: \[([^\]]+)\]", job("report")).group(1).split(", ")
        self.assertIn("compat", needs)

    def test_the_programs_are_read_from_the_commit_of_the_release(self):
        # the commit of the tag v0.1.0: a later change cannot edit what it judges
        self.assertIn("ref: df87be9e853fe0140a8286f93207a58004025fd7\n", self.job)

    def ready(self, **env):
        """Runs the step that says whether the programs can be run -> (exit status, what it printed and put in the summary)."""
        if os.name == "nt" or not shutil.which("bash"):
            self.skipTest("bash is not installed")
        part = self.job[self.job.index("- id: ready\n"):]
        script = textwrap.dedent(re.search(r"        run: \|\n((?:          .*\n|\n)+)", part).group(1))
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary")
            env = {**os.environ, "KIT": "success", "ANTT": "success", "SOURCES": "success", "IMAGE": "python@sha256:1",
                   "GITHUB_STEP_SUMMARY": str(summary), **env}
            done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, capture_output=True, text=True, timeout=60)
            return done.returncode, done.stdout + (summary.read_text(encoding="utf-8") if summary.exists() else "")

    def test_with_everything_there_the_programs_run(self):
        self.assertEqual(self.ready(), (0, ""))

    # A green run is what tools/ci/lanes.py reads as "this commit is checked", so a night that judged nothing must not be green.
    def test_a_missing_artifact_or_network_is_red_and_says_not_run_and_which(self):
        for env, which in (({"KIT": "failure"}, "cache"), ({"ANTT": "failure"}, "cache"), ({"SOURCES": "failure"}, "network"),
                           ({"IMAGE": ""}, "network")):
            with self.subTest(env=env):
                status, said = self.ready(**env)
                self.assertEqual(status, 1, said)
                self.assertIn(f"::error::not run: {which}: ", said)
                self.assertIn("No promise was judged", said)
                self.assertNotIn("no longer pass", said)
        # nothing may turn that red into green: not the step, not the job, and the programs do not run after it
        self.assertEqual(self.job.count("continue-on-error"), 3)
        self.assertNotIn("continue-on-error", self.job[self.job.index("- id: image\n"):])
        self.assertNotRegex(self.job[self.job.index("- id: ready\n"):], r"(?m)^ +if: ")


if __name__ == "__main__":
    unittest.main()
