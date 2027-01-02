#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0
"""Who reads a Markdown file of stack/ or antt/, so that a change to prose runs the tests that read it and no others.

The answer comes from the sources, not from a list of documents: `include_str!` and its kind, resolved exactly; a string that names
the file; a planted bug of stack/controls.py in it. A source of a crate selects that crate. A source whose tests the first stage
runs on every pull request (cargo-rattle, tools/, .github/) selects nothing more. A reader that is none of these, or one that walks
over Markdown files whose folder is not written in WALKERS, makes the answer unknown, and plan.py then selects what it selected
before: too much, never too little.

A tree of sources or data (GATED) is never asked: a gate may walk it and refuse a file that does not belong there, without ever
naming Markdown (library_gate and port_gate of crate antt do). A Markdown file in one selects what it did before.
"""
import os
import re
from pathlib import Path

import stack_scope

AREAS = ("stack", "antt")
# The trees that gates walk: the fixtures, and every folder of sources, specs or proofs (antt/lib/src, antt/port/*/src, ...).
GATED = re.compile(r"^(?:antt/fixtures/|(?:antt|stack)/(?:[^/]+/)*(?:src|specs|proofs|lemmas)/)")
SKIP = {"target", "node_modules", "__pycache__", ".git"}
SOURCES = {"", ".rs", ".py", ".sh", ".ps1", ".bzl", ".bazel", ".js", ".mjs", ".ts", ".c", ".h"}
INCLUDE = re.compile(r'\binclude(?:_str|_bytes)?!\s*\(\s*"([^"]+\.md)"\s*\)')
NAMES = re.compile(r'''"([^"\n]*\.md)"|'([^'\n]*\.md)\'''')
# A source that finds Markdown files by their ending: which ones it reads is not in a string.
BY_ENDING = re.compile(r'''Some\("md"\)|(?:extension|suffix)[^\n]*["']\.?md["']|(?:r?glob|glob!?)\s*\(\s*\[?\s*["'][^"'\n]*\*[^"'\n]*\.md["']'''
                       r'''|(?:ends_?with|endsWith)\s*\(\s*["']\.md["']''')
# The folders that the sources which do so walk. test_plan.py fails for one of the tree that is not here, and plan.py takes it
# for unknown until it is.
WALKERS = {
    "antt/crates/antt/tests/fixture_gate.rs": ("antt/fixtures/",),
    "antt/crates/antt-elab/src/matter/tests.rs": ("antt/docs/",),
    "antt/tools/codes-page/codes.py": ("antt/docs/",),
}


def sources(root, area):
    """(path from the root, text without comment lines) of the sources under `area`."""
    for folder, dirs, files in os.walk(Path(root) / area):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for name in sorted(files):
            if os.path.splitext(name)[1] not in SOURCES:
                continue
            path = Path(folder, name)
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if "md" in text:
                lines = (line for line in text.split("\n") if not line.lstrip().startswith("//") and
                         not (line.lstrip().startswith("#") and not line.lstrip().startswith("#[") and not line.startswith("#!")))
                yield path.relative_to(root).as_posix(), "\n".join(lines)


def names(reader, text, path):
    """Whether a string or an include of `reader` can mean the file `path`."""
    folder = os.path.dirname(path)
    for found in INCLUDE.finditer(text):
        if os.path.normpath(os.path.join(os.path.dirname(reader), found[1])).replace(os.sep, "/") == path:
            return True
    rest = INCLUDE.sub("", text)
    for found in NAMES.finditer(rest):
        said = re.sub(r"^(?:\.\.?/|/)+", "", found[1] or found[2])
        if "/" in said:
            if path == said or path.endswith("/" + said):
                return True
        elif said == os.path.basename(path):
            # A bare name means a file beside or above the source, or one whose folder the source names too.
            above = reader.startswith(folder + "/")
            if above or re.search(r'''["']%s["']''' % re.escape(os.path.basename(folder)), rest):
                return True
    return False


class Readers:
    def __init__(self, root, antt_graph, stack_graph, crate_of):
        self.root, self.antt_graph, self.stack_graph, self.crate_of = Path(root), antt_graph, stack_graph, crate_of
        self._sources = {}

    def of(self, path):
        """(antt crates, paths that stand for stack crates) that a change to `path` selects, or None when that is not known."""
        area = path.split("/", 1)[0]
        if GATED.match(path):
            return None
        # (a file that is not there was removed or renamed away: a link or a walk may miss it, so it counts as unknown)
        if area not in AREAS or not path.endswith(".md") or not (self.root / path).is_file() or not self.antt_graph or not self.stack_graph:
            return None
        if area not in self._sources:
            self._sources[area] = list(sources(self.root, area))
        crates, stack = set(), set()
        for reader, text in self._sources[area]:
            if reader == "stack/controls.py":
                continue    # its rows say which crate a file belongs to, below
            if BY_ENDING.search(text):
                if reader not in WALKERS:
                    return None    # which Markdown files it reads is not known
                if not (path.startswith(WALKERS[reader]) or names(reader, text, path)):
                    continue
            elif not names(reader, text, path):
                continue
            if area == "antt":
                crate = self.crate_of(reader, self.antt_graph)
                if crate is None:
                    return None
                crates.add(crate)
            else:
                parts = reader.split("/")
                if len(parts) > 2 and parts[1] in self.stack_graph:
                    stack.add(reader)
                elif not (len(parts) > 2 and parts[1] in stack_scope.QUIET):
                    return None
        controls = self.root / "stack/controls.py"
        if area == "stack" and controls.is_file():
            for row in stack_scope.load_controls(controls):
                if "stack/" + row[1] == path:
                    stack.add(f"stack/{row[0]}/{os.path.basename(path)}")
        return crates, stack
