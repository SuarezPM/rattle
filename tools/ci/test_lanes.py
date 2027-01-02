# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0
"""lanes.py: a lane runs when something changed, and a red lane has exactly one issue."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lanes as L  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40


class Fake:
    """A stand-in for subprocess.run that answers like `gh` and records what it was asked."""

    def __init__(self, green=OTHER, issues=(), fail=()):
        self.green, self.issues, self.fail, self.calls = green, list(issues), set(fail), []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd[1:])
        a = cmd[1:]
        key = a[0] if a[0] != "issue" else "issue " + a[1]
        if key in self.fail:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="boom")
        if a[0] == "api":
            return types.SimpleNamespace(returncode=0, stdout=(self.green or "") + "\n", stderr="")
        if key == "issue list":
            return types.SimpleNamespace(returncode=0, stdout=json.dumps(self.issues), stderr="")
        if key == "issue create":
            return types.SimpleNamespace(returncode=0, stdout="https://github.com/o/r/issues/9\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def verbs(self):
        return [" ".join(c[:2]) if c[0] == "issue" else c[0] for c in self.calls]


class Changed(unittest.TestCase):
    def test_the_commit_of_the_last_green_run_is_not_a_change(self):
        self.assertFalse(L.changed("o/r", "p.yml", SHA, Fake(green=SHA)))

    def test_another_commit_is_a_change(self):
        self.assertTrue(L.changed("o/r", "p.yml", SHA, Fake(green=OTHER)))

    def test_a_lane_that_was_never_green_runs(self):
        self.assertTrue(L.changed("o/r", "p.yml", SHA, Fake(green="")))

    def test_an_answer_that_is_not_a_commit_runs_the_lane(self):
        self.assertTrue(L.changed("o/r", "p.yml", SHA, Fake(green="null")))

    def test_a_failing_question_runs_the_lane(self):
        self.assertTrue(L.changed("o/r", "p.yml", SHA, Fake(green=SHA, fail=["api"])))

    def test_only_runs_on_main_are_asked_for(self):
        f = Fake()
        L.changed("o/r", "p.yml", SHA, f)
        self.assertIn("branch=main", f.calls[0][1])
        self.assertIn("status=success", f.calls[0][1])


class Since(unittest.TestCase):
    def test_only_a_green_push_run_on_main_counts_and_the_command_prints_its_commit(self):
        for green, said in ((OTHER, OTHER + "\n"), ("", "\n")):
            f = Fake(green=green)
            out = io.StringIO()
            with mock.patch.object(L.gh, "__defaults__", (f,)), mock.patch.object(L.last_green_sha, "__defaults__", (f, "", False)), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(L.main(["since", "--repo", "o/r", "--workflow", "ci.yml"]), 0)
            self.assertEqual(out.getvalue(), said)
            self.assertIn("branch=main&status=success&event=push&", f.calls[0][1])


class SinceUnknown(unittest.TestCase):
    def test_a_question_that_github_did_not_answer_is_an_error_and_not_no_run(self):
        for answer in (Fake(fail=["api"]), Fake(green="<html>502</html>")):
            out = io.StringIO()
            with mock.patch.object(L.gh, "__defaults__", (answer,)), mock.patch.object(L.last_green_sha, "__defaults__", (answer, "", False)), \
                    contextlib.redirect_stdout(out), self.assertRaises(RuntimeError):
                L.main(["since", "--repo", "o/r", "--workflow", "ci.yml"])
            self.assertEqual(out.getvalue(), "")


class Report(unittest.TestCase):
    def test_red_with_no_issue_opens_exactly_one(self):
        f = Fake()
        self.assertIn("opened", L.report("o/r", "lane is red", "red", "u", SHA, f))
        self.assertEqual(f.verbs().count("issue create"), 1)

    def test_red_with_an_open_issue_comments_and_opens_nothing(self):
        f = Fake(issues=[{"number": 4, "title": "lane is red"}])
        L.report("o/r", "lane is red", "red", "u", SHA, f)
        self.assertEqual(f.verbs().count("issue create"), 0)
        self.assertEqual(f.verbs().count("issue comment"), 1)

    def test_an_issue_with_another_title_is_not_ours(self):
        f = Fake(issues=[{"number": 4, "title": "lane is red, a bit"}])
        L.report("o/r", "lane is red", "red", "u", SHA, f)
        self.assertEqual(f.verbs().count("issue create"), 1)

    def test_green_closes_the_open_issue_and_says_so(self):
        f = Fake(issues=[{"number": 4, "title": "lane is red"}])
        self.assertIn("closed", L.report("o/r", "lane is red", "green", "u", SHA, f))
        self.assertEqual(f.verbs().count("issue close"), 1)

    def test_green_with_no_issue_writes_nothing(self):
        f = Fake()
        L.report("o/r", "lane is red", "green", "u", SHA, f)
        self.assertEqual(f.verbs(), ["issue list"])

    def test_a_failed_listing_is_an_error_not_a_second_issue(self):
        with self.assertRaises(RuntimeError):
            L.report("o/r", "t", "red", "u", SHA, Fake(fail=["issue list"]))

    def test_a_failed_comment_on_a_red_lane_is_an_error_not_a_report(self):
        run = Fake(issues=[{"number": 4, "title": "T"}], fail=["issue comment"])
        with self.assertRaises(RuntimeError):
            L.report("o/r", "T", "red", "u", SHA, runner=run)

    def test_a_failed_close_is_an_error_not_a_report(self):
        run = Fake(issues=[{"number": 4, "title": "T"}], fail=["issue close"])
        with self.assertRaises(RuntimeError):
            L.report("o/r", "T", "green", "u", SHA, runner=run)

    def test_a_failed_comment_on_a_green_lane_is_an_error_and_closes_nothing(self):
        run = Fake(issues=[{"number": 4, "title": "T"}], fail=["issue comment"])
        with self.assertRaises(RuntimeError):
            L.report("o/r", "T", "green", "u", SHA, runner=run)
        self.assertFalse(any(c[:2] == ["issue", "close"] for c in run.calls))

    def test_a_failed_creation_is_an_error(self):
        with self.assertRaises(RuntimeError):
            L.report("o/r", "t", "red", "u", SHA, Fake(fail=["issue create"]))

    def test_the_issue_is_found_by_its_label(self):
        f = Fake()
        L.find_issue("o/r", "t", f)
        self.assertIn(L.LABEL, f.calls[0])


class Private(unittest.TestCase):
    """report-private: a red night of random input is told without what it found."""
    URL = "https://github.com/o/r/actions/runs/7"

    def tell(self, fake):
        return L.report_private("o/r", "CI lane red: nightly-fuzz", self.URL, SHA, "7", fake)

    def body(self, fake):
        call = next(c for c in fake.calls if c[:2] in (["issue", "create"], ["issue", "comment"]))
        return call[call.index("--body") + 1]

    def test_red_with_no_issue_opens_one_that_names_the_run_and_the_shard(self):
        fake = Fake(green="fuzz, Linux, shard 3\nthe night in numbers")
        self.assertIn("opened", self.tell(fake))
        body = self.body(fake)
        self.assertIn(self.URL, body)
        self.assertIn("Failed: fuzz, Linux, shard 3; the night in numbers", body)
        self.assertIn("in private (SECURITY.md)", body)
        self.assertEqual(fake.verbs().count("issue create"), 1)

    def test_only_the_jobs_that_did_not_pass_are_asked_for_and_only_their_names(self):
        fake = Fake()
        self.tell(fake)
        ask = next(c for c in fake.calls if c[0] == "api")
        self.assertIn("repos/o/r/actions/runs/7/jobs?per_page=100", ask)
        self.assertEqual(ask[ask.index("--jq") + 1],
                         '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "cancelled") | .name')

    def test_an_open_issue_gets_a_comment_and_no_second_issue(self):
        fake = Fake(green="fuzz, Linux, shard 3", issues=[{"number": 4, "title": "CI lane red: nightly-fuzz"}])
        self.assertEqual(self.tell(fake), "commented on issue 4")
        self.assertEqual(self.body(fake), f"Red on {SHA[:12]}: {self.URL}\n\nFailed: fuzz, Linux, shard 3")
        self.assertNotIn("issue create", fake.verbs())
        self.assertNotIn("issue close", fake.verbs())

    def test_the_night_is_told_even_if_github_does_not_name_the_jobs(self):
        fake = Fake(fail=("api",))
        self.assertIn("opened", self.tell(fake))
        self.assertIn("The run says which job.", self.body(fake))

    def test_a_failed_creation_of_the_private_issue_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.tell(Fake(fail=("issue create",)))


class Nights(unittest.TestCase):
    """The nights with random input tell people when they are red, and nothing else from the run reaches the issue."""
    ROOT = Path(__file__).resolve().parents[2]

    def jobs(self):
        for name in ("nightly-fuzz", "nightly-stack-fuzz", "nightly-packages"):
            path = self.ROOT / ".github/workflows" / (name + ".yml")
            if not path.is_file():
                self.skipTest("this tree has no " + name)
            text = path.read_text(encoding="utf-8")
            yield name, text, text[text.index("\n  alert:\n"):]

    def test_every_job_of_a_night_is_one_that_the_alert_waits_for(self):
        for name, text, job in self.jobs():
            jobs = set(re.findall(r"^  ([a-z-]+):\n", text[text.index("\njobs:\n"):], re.M)) - {"selftest", "alert"}
            needs = re.search(r"    needs: \[(.*)\]\n", job)[1].split(", ")
            self.assertEqual(set(needs), jobs, name)

    def test_the_alert_runs_for_main_only_and_never_closes_or_passes_a_finding(self):
        for name, _, job in self.jobs():
            self.assertIn("if: ${{ always() && github.ref == 'refs/heads/main' && github.event_name != 'pull_request' }}", job, name)
            self.assertIn(f'lanes.py report-private --repo "$REPO" --title "CI lane red: {name}" --url "$URL" --sha "$SHA" --run-id "$RUN_ID"\n', job, name)
            self.assertNotIn("download-artifact", job, name)
            self.assertNotIn("needs.gate.outputs", job, name)

    def test_the_alert_speaks_for_a_failed_night_and_not_for_one_that_gave_way(self):
        if os.name == "nt" or not shutil.which("bash"):
            self.skipTest("bash is not installed")
        for name, _, job in self.jobs():
            script = textwrap.dedent(job[job.index("        run: |\n") + len("        run: |\n"):])
            script = script.replace("python3 -B tools/ci/lanes.py", "echo TOLD")
            for results, event, told in (("success failure", "schedule", True), ("failure skipped", "workflow_dispatch", True),
                                         ("success cancelled", "schedule", True), ("success cancelled", "workflow_dispatch", False),
                                         ("success skipped skipped success", "schedule", False), ("success success", "schedule", False)):
                with self.subTest(night=name, results=results, event=event):
                    done = subprocess.run(["bash", "-e", "-c", script], env={**os.environ, "RESULTS": results, "EVENT": event},
                                          capture_output=True, text=True, check=True)
                    self.assertEqual("TOLD" in done.stdout, told, done.stdout)


class Busy(unittest.TestCase):
    """A night by hand does not take the slots of a pull request that touches the compiler."""

    def run_with(self, runs, files):
        def fake(cmd, **kw):
            url = cmd[2]
            if "/actions/workflows/" in url:
                self.assertIn("/actions/workflows/ci.yml/runs?event=pull_request", url)
                status = url.split("status=")[1].split("&")[0]
                return types.SimpleNamespace(returncode=0, stdout=json.dumps(runs.get(status, [])), stderr="")
            number = url.split("/pulls/")[1].split("/")[0]
            return types.SimpleNamespace(returncode=0, stdout="\n".join(files.get(int(number), [])) + "\n", stderr="")
        return L.busy("o/r", "ci.yml", ["rattle/", "antt/"], runner=fake)

    def test_a_pull_request_that_touches_rattle_and_runs_makes_the_night_wait(self):
        self.assertEqual(self.run_with({"in_progress": [[191]]}, {191: ["rattle/compiler/a.rt", "docs/x.md"]}), [191])

    def test_a_queued_run_counts_too(self):
        self.assertEqual(self.run_with({"queued": [[7]]}, {7: ["antt/crates/a.rs"]}), [7])

    def test_a_pull_request_that_touches_only_other_things_does_not(self):
        self.assertEqual(self.run_with({"in_progress": [[5]]}, {5: ["docs/ci.md", "stack/http/a.rs"]}), [])

    def test_a_run_that_names_no_pull_request_counts(self):
        self.assertEqual(self.run_with({"in_progress": [[]]}, {}), [0])

    def test_nothing_running_is_not_busy(self):
        self.assertEqual(self.run_with({}, {}), [])

    def test_an_answer_that_is_not_json_counts_as_busy_and_is_said(self):
        garbled = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout="<html>rate limited</html>", stderr="")  # noqa: E731
        self.assertIn(-1, L.busy("o/r", "ci.yml", ["rattle/"], runner=garbled))

    def test_a_question_that_github_cannot_answer_counts_as_busy_and_is_said(self):
        down = lambda cmd, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="boom")  # noqa: E731
        self.assertIn(-1, L.busy("o/r", "ci.yml", ["rattle/"], runner=down))

    def test_a_token_that_may_not_read_the_files_of_a_pull_request_counts_as_busy(self):
        def fake(cmd, **kw):
            if "/actions/workflows/" in cmd[2]:
                out = json.dumps([[9]] if "status=queued" in cmd[2] else [])
                return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
            return types.SimpleNamespace(returncode=1, stdout="", stderr="HTTP 403")
        self.assertEqual(L.busy("o/r", "ci.yml", ["rattle/"], runner=fake), [-1])


class Workflows(unittest.TestCase):
    """The jobs that call lanes.py report only for main, and count a lane that ran out of time as red."""
    ROOT = Path(__file__).resolve().parents[2]

    def reports(self):
        found = []
        for name in ("platforms.yml", "stack-cloud.yml", "nightly.yml", "nightly-bench.yml"):
            path = self.ROOT / ".github/workflows" / name
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                job = text[text.index("\n  report:\n"):]
                found.append((name, job[:job.index("steps:")], job))
        return found

    def nightly(self):
        path = self.ROOT / ".github/workflows/nightly.yml"
        if not path.is_file():
            self.skipTest("this tree has no nightly.yml")
        return path.read_text(encoding="utf-8")

    def test_a_night_with_a_skipped_job_is_red_when_a_compiler_is_pinned(self):
        text = self.nightly()
        job = text[text.index("\n  report:\n"):]
        self.assertIn("PINNED: ${{ needs.changed.outputs.pinned }}", job)
        self.assertIn('if [ "$PINNED" = true ]; then case " $RESULTS " in *" skipped "*) state=red;; esac; fi', job)

    def test_a_red_night_makes_the_run_red_too(self):
        text = self.nightly()
        job = text[text.index("\n  report:\n"):]
        self.assertIn('if [ "$state" = red ]; then exit 1; fi', job)
        self.assertLess(job.index("lanes.py report"), job.index('if [ "$state" = red ]; then exit 1; fi'))

    def test_a_program_that_only_the_checks_at_run_time_break_makes_the_night_red(self):
        text = self.nightly()
        job = text[text.index("\n  unproved:\n"):text.index("\n  select:\n")]
        self.assertIn('both_modes.py --rattle "$RATTLE" --std "$RUNNER_TEMP/std" > "$RUNNER_TEMP/both" || status=$?\n', job)
        self.assertIn('          exit "$status"\n', job)
        report = text[text.index("\n  report:\n"):]
        self.assertIn(" unproved,", report[:report.index("steps:")])

    def test_a_red_variant_group_makes_the_night_red(self):
        text = self.nightly()
        job = text[text.index("\n  variants:\n"):text.index("\n  antt-long:\n")]
        self.assertIn('"--test_env=VARIANTS=$group" //tests/programs:variants_test; then', job)
        self.assertIn("result=FAILED; failed=1; fi", job)
        self.assertIn('          exit "$failed"\n', job)
        self.assertNotIn("continue-on-error", job)
        report = text[text.index("\n  report:\n"):]
        self.assertIn(" variants,", report[:report.index("steps:")])

    def test_the_night_looks_for_a_pull_request_first_and_runs_at_most_eight_tests_and_proofs_at_once(self):
        text = self.nightly()
        self.assertIn("tools/ci/lanes.py busy", text)
        self.assertIn("--workflow ci.yml --prefix rattle/ --prefix antt/", text)
        self.assertIn("--budget 5400 --max-shards 16 --shard-limit 350", text)    # the night's shards run to 146 minutes, not 120
        self.assertNotIn("pull-requests", text)    # not needed: a run showed the files of a pull request are readable with actions and contents
        for name in ("tests", "proofs"):
            job = text[text.index(f"\n  {name}:\n"):]
            self.assertIn("max-parallel: 4", job[:job.index("steps:")], name)

    def test_busy_comes_before_ask_so_that_a_night_that_waits_has_no_changed_output_and_opens_no_issue(self):
        text = self.nightly()
        self.assertLess(text.index("      - id: busy\n"), text.index("      - id: ask\n"))
        job = text[text.index("\n  report:\n"):]
        self.assertIn("needs.changed.outputs.changed == 'true'", job[:job.index("steps:")])
        self.assertNotIn("changed != ''", job)

    def test_a_night_by_hand_that_waits_ends_red_and_the_scheduled_night_never_waits(self):
        text = self.nightly()
        step = text[text.index("      - id: busy\n"):text.index("      - id: pin\n")]
        self.assertIn("if: ${{ github.event_name == 'workflow_dispatch' }}", step)
        self.assertIn("exit 1;;", step)    # a green run would count as the night of this commit
        self.assertLess(step.index("busy=true*)"), step.index("exit 1;;"))
        self.assertIn("changed: ${{ steps.ask.outputs.changed }}", text)

    def test_the_shards_of_the_night_run_whenever_their_targets_were_selected(self):
        text = self.nightly()
        for name in ("tests", "proofs"):
            job = text[text.index(f"\n  {name}:\n"):]
            head = job[:job.index("steps:")]
            self.assertIn("needs.select.result == 'success'", head, name)
            self.assertNotIn("if: false", head, name)

    def test_there_is_a_report_job_to_look_at(self):
        self.assertTrue(self.reports())

    def test_a_report_job_runs_only_for_main(self):
        for name, head, _ in self.reports():
            self.assertIn("github.ref == 'refs/heads/main'", head, name)

    def test_a_report_job_runs_when_the_lane_was_cancelled_and_says_what_to_do_then(self):
        for name, head, job in self.reports():
            if name in ("nightly.yml", "nightly-bench.yml"):  # it joins the results of all its jobs and reads them in the script
                self.assertIn('"$EVENT" = schedule', job, name)
                self.assertIn('*" cancelled "*', job, name)
            else:
                self.assertIn("cancelled", head, name)
                self.assertIn('"$EVENT" != schedule', job, name)



class Platforms(unittest.TestCase):
    """platforms.yml runs the tests of stack/ and of cargo-rattle on macOS and Windows, and a red one is reported."""
    PATH = Path(__file__).resolve().parents[2] / ".github/workflows/platforms.yml"

    def setUp(self):
        if not self.PATH.is_file():
            self.skipTest("this tree has no platforms.yml")
        self.text = self.PATH.read_text(encoding="utf-8")

    def test_the_tests_of_stack_and_of_cargo_rattle_run_on_both_and_neither_may_fail_unseen(self):
        job = self.text[self.text.index("\n  tests:\n"):self.text.index("\n  report:\n")]
        self.assertIn("os: macos-latest, stack: stack/test.sh }", job)
        self.assertIn("os: windows-latest, stack: 'stack\\test.ps1' }", job)
        self.assertIn("          ${{ matrix.stack }}\n", job)
        self.assertIn('''        if: ${{ !cancelled() }}
        run: python -B -m unittest discover -s stack/cargo-rattle/tests -p "test_*.py"
''', job)
        self.assertNotIn("continue-on-error", job)

    def test_the_lane_is_green_only_if_the_builds_and_the_tests_are(self):
        self.assertIn("    needs: [changed, build, tests]\n", self.text)
        self.assertIn("RESULTS: ${{ needs.build.result }} ${{ needs.tests.result }}\n", self.text)
        report = NoCompiler("report").report
        for results, event, state in (("success success", "schedule", "green"), ("success failure", "schedule", "red"),
                                      ("failure success", "schedule", "red"), ("success cancelled", "schedule", "red"),
                                      ("success skipped", "schedule", "red"), ("success failure", "workflow_dispatch", "red"),
                                      ("success cancelled", "workflow_dispatch", None), ("cancelled success", "workflow_dispatch", None)):
            with self.subTest(results=results, event=event):
                status, told, said = report("platforms.yml", "true", "true", results, event)
                self.assertEqual((status, told), (0, state), said)


class NoCompiler(unittest.TestCase):
    """The real report step of each lane that needs a pinned compiler, run with bash and a stand-in for `python3`."""
    ROOT = Path(__file__).resolve().parents[2]

    def report(self, workflow, ours, pinned, results, event="schedule"):
        """-> (exit status, the state that lanes.py was told or None, what was printed)."""
        if os.name == "nt" or not shutil.which("bash"):
            self.skipTest("bash is not installed")
        path = self.ROOT / ".github/workflows" / workflow
        if not path.is_file():
            self.skipTest(f"this tree has no {workflow}")
        text = path.read_text(encoding="utf-8")
        job = text[text.index("\n  report:\n"):]
        if workflow.startswith("nightly"):
            self.assertIn("OURS: ${{ github.repository == 'rattle-foundation/rattle' }}\n", job)
        script = textwrap.dedent(re.search(r"        run: \|\n((?:          .*\n|\n)+)", job).group(1))
        with tempfile.TemporaryDirectory() as tmp:
            told = Path(tmp, "told")
            stub = Path(tmp, "python3")
            stub.write_text('#!/usr/bin/env bash\necho "$*" > "$TOLD"\n', encoding="utf-8")
            stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}", "TOLD": str(told), "OURS": ours, "PINNED": pinned,
                   "RESULTS": results, "EVENT": event, "REPO": "o/r", "SHA": "0" * 40, "URL": "u"}
            done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, capture_output=True, text=True, timeout=60)
            state = re.search(r"--state (\w+)", told.read_text(encoding="utf-8")).group(1) if told.exists() else None
            return done.returncode, state, done.stdout + done.stderr

    # A green run is what lanes.py reads as "this commit is checked".
    def test_in_our_repository_a_night_without_a_compiler_is_red(self):
        for workflow in ("nightly.yml", "nightly-bench.yml"):
            for pinned in ("false", ""):
                with self.subTest(workflow=workflow, pinned=pinned):
                    status, state, said = self.report(workflow, "true", pinned, "success skipped")
                    self.assertEqual((status, state), (1, "red"), said)
                    self.assertIn("::error::not run: ", said)

    def test_a_fork_without_a_compiler_stays_quiet(self):
        for workflow, told in (("nightly.yml", "green"), ("nightly-bench.yml", None)):
            with self.subTest(workflow=workflow):
                status, state, said = self.report(workflow, "false", "false", "success skipped")
                self.assertEqual((status, state), (0, told), said)
                self.assertNotIn("::error::", said)

    def test_a_night_with_a_compiler_is_green_as_before(self):
        for workflow in ("nightly.yml", "nightly-bench.yml"):
            with self.subTest(workflow=workflow):
                status, state, said = self.report(workflow, "true", "true", "success success")
                self.assertEqual((status, state), (0, "green"), said)
                self.assertNotIn("not run:", said)

if __name__ == "__main__":
    unittest.main()
