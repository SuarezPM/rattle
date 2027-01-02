#!/usr/bin/env python3
# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""Plants faults in a copy of the kernel antt-judge and says which of them no test sees. README.md says what for.

usage: run.py --tree TREE --work DIR [--jobs N] [--mutants LIST.json] FILE.rs|NUMBER ...
       run.py --self-test

TREE is an antt tree (the folder that holds Cargo.toml and crates/). It is only read. Everything is written under DIR.
The files are named from kernels/judge/src, as `cof.rs`; a number is a fault's place in the list, from 1.
Exit status: 0 if the run is whole, 1 if the tests fail with no fault awake, 3 if it could not run.
"""

import argparse
import collections
import concurrent.futures
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True  # nothing is written into the tree that holds this tool
import plant  # noqa: E402

SOURCES = "kernels/judge/src"
COPIED = ("Cargo.toml", "Cargo.lock", "crates", "kernels", "tools", "fixtures", "lib", ".cargo", "rust-toolchain.toml")
# A planted text has warnings that the kernel's own doesn't, and an operator that is changed may overflow at sight.
FLAGS = "--cap-lints=allow -Aarithmetic_overflow -Aunconditional_panic"
BUILD = {
    "RUSTFLAGS": FLAGS,
    "CARGO_PROFILE_DEV_OPT_LEVEL": "2",
    "CARGO_PROFILE_DEV_DEBUG_ASSERTIONS": "false",
    "CARGO_PROFILE_DEV_OVERFLOW_CHECKS": "true",
}
# The quick ones first, since the first that fails is enough.
KERNEL_TESTS = (
    "antt_judge",
    "antt_judge_rules_typed",
    "antt_judge_declarations",
    "antt_judge_cheap",
    "antt_judge_sessions",
    "antt_judge_door",
)
SLOW_KERNEL_TESTS = ("antt_judge_runs",)
SECONDS = {"kernel": 90, "gate": 300}
# In memory, and not of address space: the kernel reserves much more than it uses.
KIBIBYTES = 3 << 20
LOOK_EVERY = 0.2

SWITCH = """
/// Which planted fault is awake: the number in `ANTT_KERNEL_FAULT`, and none without it.
pub mod fault {
    use std::sync::atomic::{AtomicU32, Ordering::Relaxed};
    static AWAKE: AtomicU32 = AtomicU32::new(0);
    // Read before `main`, so that a question costs one load.
    #[used]
    #[cfg_attr(target_os = "macos", unsafe(link_section = "__DATA,__mod_init_func"))]
    #[cfg_attr(not(target_os = "macos"), unsafe(link_section = ".init_array"))]
    static FIRST: extern "C" fn() = {
        extern "C" fn first() {
            if let Ok(n) = std::env::var("ANTT_KERNEL_FAULT") {
                AWAKE.store(n.parse().expect("a number"), Relaxed);
            }
        }
        first
    };
    #[inline(always)]
    pub fn on(n: u32) -> bool {
        AWAKE.load(Relaxed) == n
    }
}
"""


class CouldNotRun(Exception):
    pass


def inside(file):
    return file.split("judge/src/")[1]


def listed(tree, given):
    """What cargo-mutants finds in the kernel. A fault's number is its place here."""
    if given:
        with open(given) as f:
            return json.load(f)
    done = subprocess.run(
        ["cargo", "mutants", "--list", "--json", "-p", "antt-judge"], cwd=tree, capture_output=True, text=True
    )
    if done.returncode:
        raise CouldNotRun("cargo mutants --list: " + done.stderr.strip()[-300:])
    return json.loads(done.stdout)


def write(originals, sources, chosen, lost):
    """Every source with its faults asleep in it. What can't be planted goes into `lost`, with the reason."""
    for folder, _, names in os.walk(originals):
        for name in names:
            path = os.path.relpath(os.path.join(folder, name), originals)
            with open(os.path.join(originals, path)) as f:
                text = f.read()
            if path in chosen:
                text, more = plant.planted(text, {n: m for n, m in chosen[path].items() if n not in lost})
                lost.update(more)
            if path == "lib.rs":
                text += SWITCH
            to = os.path.join(sources, path)
            with open(to) as f:
                same = f.read() == text
            if not same:
                with open(to, "w") as f:
                    f.write(text)


def guilty(tree, message):
    """The faults that an error of rustc is about."""
    spans = list(message["spans"])
    for s in message["spans"]:
        within = s.get("expansion")
        while within:
            spans.append(dict(within["span"], is_primary=False))
            within = within["span"].get("expansion")
    found = []
    for s in spans:
        path = os.path.join(tree, s["file_name"])
        if (not s["is_primary"] and found) or not os.path.exists(path):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        text = raw.decode()
        place = len(raw[: s["byte_start"]].decode(errors="ignore"))
        if (message.get("code") or {}).get("code") == "E0004":  # a `match` that is no longer exhaustive
            found += plant.arms_after(text, len(raw[: s["byte_end"]].decode(errors="ignore")))
        else:
            found += plant.blamed(text, place + 1)
    return found


def build(tree, chosen, lost, env):
    """Plants and compiles until rustc has no more to say, without the faults that it refuses."""
    originals = os.path.join(os.path.dirname(tree), "originals")
    shutil.copytree(os.path.join(tree, SOURCES), originals)
    for how in (["build"], ["test", "--no-run"]):
        while True:
            write(originals, os.path.join(tree, SOURCES), chosen, lost)
            done = subprocess.run(
                ["cargo", *how, "--offline", "-p", "antt-judge", "--message-format=json"],
                cwd=tree,
                env=env,
                capture_output=True,
                text=True,
            )
            if done.returncode == 0:
                break
            dropped = 0
            for line in done.stdout.splitlines():
                said = json.loads(line) if line.startswith("{") else {}
                message = said.get("message") or {}
                if said.get("reason") != "compiler-message" or message.get("level") != "error":
                    continue
                for n in guilty(tree, message):
                    if n not in lost:
                        lost[n] = "rustc: " + message["message"][:80]
                        dropped += 1
            if not dropped:
                raise CouldNotRun("the build fails, and no fault is to blame: " + done.stderr.strip()[-400:])


def programs(tree, env):
    """{name: path} of the test programs of the kernel, and the fixture gate."""
    found = {}
    for words in (["-p", "antt-judge"], ["-p", "antt", "--test", "fixture_gate"]):
        done = subprocess.run(
            ["cargo", "test", "--no-run", "--offline", *words, "--message-format=json"],
            cwd=tree,
            env=env,
            capture_output=True,
            text=True,
        )
        if done.returncode:
            raise CouldNotRun("the tests don't build: " + done.stderr.strip()[-400:])
        for line in done.stdout.splitlines():
            said = json.loads(line) if line.startswith("{") else {}
            if said.get("executable") and said["profile"]["test"]:
                found[said["target"]["name"].replace("-", "_")] = said["executable"]
    return found


def resident(pid):
    """KiB in memory, or None if the system doesn't say."""
    try:
        with open("/proc/%d/status" % pid) as f:
            found = re.search(r"VmRSS:\s+(\d+)", f.read())
    except OSError:
        said = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout
        found = re.search(r"(\d+)", said)
    return int(found[1]) if found else None


def watched(command, cwd, env, seconds):
    """Status, output, and what stopped it: 'time', 'memory', 'unwatched' or None."""
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)),
    )
    why, over, end = [], threading.Event(), time.time() + seconds

    def look():
        while not over.wait(LOOK_EVERY):
            used = resident(process.pid)
            if used is None:
                if over.wait(1):  # it was about to end
                    return
                used = resident(process.pid)
            if used is None:
                why.append("unwatched")
                process.kill()
                return
            if used > KIBIBYTES or time.time() > end:
                why.append("memory" if used > KIBIBYTES else "time")
                process.kill()
                return

    watcher = threading.Thread(target=look)
    watcher.start()
    output, _ = process.communicate()
    over.set()
    watcher.join()
    return process.returncode, output, why[0] if why else None


def steps(tree, found):
    """(name, command, folder, seconds) in the order in which they run."""
    kernel, gate = os.path.join(tree, "kernels/judge"), os.path.join(tree, "crates/antt")
    for name in KERNEL_TESTS:
        yield name, [found[name]], kernel, SECONDS["kernel"]
    yield "fixture_gate", [found["fixture_gate"], "--exact", "fixture_gate"], gate, SECONDS["gate"]
    for name in SLOW_KERNEL_TESTS:
        yield name, [found[name]], kernel, SECONDS["kernel"]
    yield "native_fixture_gate", [found["fixture_gate"], "--exact", "native_fixture_gate"], gate, SECONDS["gate"]


def wake(n, tree, found):
    """Runs the tests with fault `n` awake until one sees it. 0 is no fault."""
    env, began = dict(os.environ, ANTT_KERNEL_FAULT=str(n), RUST_BACKTRACE="0"), time.time()
    row = {"fault": n, "seen_by": None}
    for name, command, folder, seconds in steps(tree, found):
        status, output, stopped = watched([*command, "--test-threads=2"], folder, env, seconds)
        if stopped or status:
            row["seen_by"] = name
            row["how"] = stopped or ("failed" if status == 101 else "ended with %d" % status)
            row["tests"] = re.findall(r"^test (\S+) \.\.\. FAILED", output, re.M)[:6]
            break
    row["seconds"] = round(time.time() - began, 1)
    return row


def run(a):
    tree, work = os.path.realpath(a.tree), os.path.realpath(a.work)
    if os.path.commonpath([tree, work]) == tree:
        raise CouldNotRun("--work lies inside --tree")
    if os.path.exists(work) and os.listdir(work):
        raise CouldNotRun("--work is not empty")
    every = listed(tree, a.mutants and os.path.realpath(a.mutants))
    chosen = collections.defaultdict(dict)
    for n, m in enumerate(every, 1):
        if inside(m["file"]) in a.faults or str(n) in a.faults:
            chosen[inside(m["file"])][n] = m
    asked = {inside(m["file"]) for m in every} | {str(n) for n in range(1, len(every) + 1)}
    if unknown := set(a.faults) - asked:
        raise CouldNotRun("no such file or fault: " + ", ".join(sorted(unknown)))
    copy = os.path.join(work, "tree")
    os.makedirs(copy)
    for name in COPIED:
        at = os.path.join(tree, name)
        if os.path.isdir(at):
            shutil.copytree(at, os.path.join(copy, name), ignore=shutil.ignore_patterns("target"))
        elif os.path.exists(at):
            shutil.copy(at, copy)
    env, lost = dict(os.environ, CARGO_TARGET_DIR=os.path.join(work, "target"), **BUILD), {}
    build(copy, chosen, lost, env)
    found = programs(copy, env)
    with open(os.path.join(work, "left-out.json"), "w") as f:
        json.dump(lost, f, indent=1)
    control = wake(0, copy, found)
    if control["seen_by"]:
        print("KERNEL-FAULTS: with no fault awake, %s fails: %s" % (control["seen_by"], control))
        return 1
    awake = [n for m in chosen.values() for n in m if n not in lost]
    rows = []
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool, open(os.path.join(work, "faults.jsonl"), "w") as out:
        running = [pool.submit(wake, n, copy, found) for n in awake]
        for one in concurrent.futures.as_completed(running):
            row = one.result()
            row["what"] = inside(every[row["fault"] - 1]["name"])
            rows.append(row)
            out.write(json.dumps(row) + "\n")
            out.flush()
    unseen = sorted((r["fault"], r["what"]) for r in rows if not r["seen_by"])
    for n, what in unseen:
        print("NOT SEEN %d: %s" % (n, what))
    print(
        "KERNEL-FAULTS: found %d, planted %d, left out %d; seen %d, not seen %d"
        % (sum(map(len, chosen.values())), len(awake), len(lost), len(rows) - len(unseen), len(unseen))
    )
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tree")
    p.add_argument("--work")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--mutants")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("faults", nargs="*")
    a = p.parse_args()
    if a.self_test:
        import cases

        return cases.run()
    if not (a.tree and a.work and a.faults):
        p.error("--tree, --work and what to plant are needed")
    try:
        return run(a)
    except CouldNotRun as e:
        print("KERNEL-FAULTS: COULD NOT RUN: %s" % e)
        return 3


if __name__ == "__main__":
    sys.exit(main())
