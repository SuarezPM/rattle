# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""stack/GUIDE.md holds the code of the app it builds, all of it and unchanged: the part of stack/guide/test.py that reads files and
runs nothing. The rest of that script builds and starts the app and needs a server."""
import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class GuideText(unittest.TestCase):
    def test_the_code_of_the_guide_is_the_code_of_the_app(self):
        spec = importlib.util.spec_from_file_location("guide_test", ROOT / "stack/guide/test.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said):
                module.check_text()
        except SystemExit:
            self.fail(said.getvalue())


if __name__ == "__main__":
    unittest.main()
