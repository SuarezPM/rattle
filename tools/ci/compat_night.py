#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""What the night says about the programs that every 0.1.x must build, run and prove (rattle/tests/compatibility).

    python3 -B tools/ci/compat_night.py --results FILE --corpus FOLDER [--not-in FOLDER] [--summary FILE]
    python3 -B tools/ci/compat_night.py --corpus FOLDER --not-in FOLDER --list

The night takes the set and its records from the release 0.1.0, which no later change can edit. --not-in keeps the programs of
--corpus that the other set lacks (those added since), and --list prints their names.

FILE is what `compatibility.py --json` wrote. That script fails on every difference from the records. Only some of them say that a
program no longer passes, and only those are red here: the build, the run, the tests, the verdict of the proof, its axioms and the
wrong variants. A clause that reads differently, or another list of proved items, is listed for someone to read.

Exit status: 0 every program passes, 1 one no longer does (an error that names them), 2 there are no results to judge (an error
that begins with `not run:`).
"""
import argparse
import json
import sys
from pathlib import Path

# the keys of a record that say whether the program still passes, beside every `rejectN`
PROMISE = ("missing", "build", "prove", "run", "proved_run", "test", "axioms")

# A record of the release that says something else than the release itself does: (program, key) -> (as recorded, as it is).
# web-service was recorded before stack/db gained `Output.id`; 0.1.0 with the sources of 0.1.0 prints the field.
RECORD_FIXES = {("web-service", "run"): ("changed: 0 }", "changed: 0, id: None }")}


def record_of(name, path):
    record = json.loads(path.read_text(encoding="utf-8"))
    for (program, key), (was, now) in RECORD_FIXES.items():
        if program == name and key in record:
            record[key] = dict(record[key], stdout=record[key]["stdout"].replace(was, now))
    return record


def broken_keys(old, seen):
    keys = set(old) | set(seen)
    return sorted(key for key in keys if (key in PROMISE or key.startswith("reject")) and old.get(key) != seen.get(key))


def names_of(corpus, not_in=None):
    def read(folder):
        return [entry["name"] for entry in json.loads((folder / "programs.json").read_text(encoding="utf-8"))["programs"]]
    left_out = set(read(not_in)) if not_in else set()
    return [name for name in read(corpus) if name not in left_out]


def judge(results, corpus, not_in=None):
    """-> ([(name, what changed, first open goal)], [names that only read differently], how many were judged)"""
    names = names_of(corpus, not_in)
    broken, other = [], []
    for name in names:
        record = corpus / "expected" / (name + ".json")
        if name not in results:
            broken.append((name, ["no result"], ""))
        elif not record.is_file():
            broken.append((name, ["no record"], ""))
        else:
            old, seen = record_of(name, record), results[name]["seen"]
            keys = broken_keys(old, seen)
            if keys:
                # the first in the order of PROMISE with what it says now, the others by name
                keys.sort(key=lambda key: PROMISE.index(key) if key in PROMISE else len(PROMISE))
                said = ["%s: %s" % (keys[0], json.dumps(seen.get(keys[0]))[:200])]
                if keys[0].startswith("reject"):
                    # the log is public, and a wrong program that is proved may be a fault of the checker (SECURITY.md)
                    said = ["%s: a wrong variant is not refused as recorded" % keys[0]]
                if keys[1:]:
                    said.append("also differs: " + ", ".join(keys[1:]))
                broken.append((name, said, results[name].get("goal", "")))
            elif results[name].get("changes"):
                other.append(name)
    return broken, other, len(names)


def report(broken, other, total):
    lines = ["## The programs that 0.1.x keeps building", ""]
    if broken:
        lines.append("**%d of %d no longer pass.** Each is a promise that this commit breaks:" % (len(broken), total))
        lines.append("")
        for name, said, goal in broken:
            lines.append("- `%s`: %s" % (name, "; ".join(said).replace("`", "'")))
            if goal:
                lines.append("  - first open goal: `%s`" % goal.replace("`", "'"))
    else:
        lines.append("All %d build, run and prove as recorded." % total)
    if other:
        lines += ["", "Not red, but to be read (a clause or a list of proved items differs from its record, see "
                      "`rattle/tests/compatibility/README.md`): " + ", ".join("`%s`" % name for name in other)]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", type=Path)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--not-in", type=Path)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    if args.list:
        print("".join(name + "\n" for name in names_of(args.corpus, args.not_in)), end="")
        return 0
    if not args.results:
        parser.error("--results or --list")
    try:
        results = json.loads(args.results.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        why = "compatibility.py left no results"
        print("::error::not run: %s. No promise was judged." % why)
        text, status = "**not run: %s** (%s). No promise was judged.\n" % (why, error), 2
    else:
        broken, other, total = judge(results, args.corpus, args.not_in)
        text, status = report(broken, other, total), 1 if broken else 0
        if broken:
            print("::error::no longer pass: %s" % ", ".join(name for name, _, _ in broken))
    print(text, end="")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(text)
    return status


if __name__ == "__main__":
    sys.exit(main())
