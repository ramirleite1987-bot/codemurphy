"""The Action explains on the run why a review is incomplete, in words the panel can diagnose."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

from codemurphy import runs
from codemurphy.config import load_config
from codemurphy.diff import parse_patch
from codemurphy.review import run_review

ACTION = Path(__file__).resolve().parents[1] / "action.yml"


def annotations(report):
    [script] = re.findall(r"-I -c '\n(.*?)\n\s*' \"\$report\"", ACTION.read_text(encoding="utf-8"), re.DOTALL)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "review.json")
        path.write_text(json.dumps(report), encoding="utf-8")
        done = subprocess.run([sys.executable, "-I", "-c", textwrap.dedent(script), str(path)],
                              capture_output=True, text=True, check=True)
    return done.stdout.splitlines()


def static_review(exclude=()):
    files = [parse_patch("app.py", "@@ -0,0 +1 @@\n+x = 1", 1), parse_patch("desktop/Cargo.lock", None, 6179)]
    return run_review(load_config({"review": {"exclude": list(exclude)}}), files, static_only=True)


class ActionWarningTests(unittest.TestCase):
    def test_a_file_without_a_patch_is_explained_and_diagnosed(self):
        [line] = annotations(static_review())
        self.assertTrue(line.startswith("::warning title=CodeMurphy::Partial coverage: 6179 of 6180 "), line)
        self.assertEqual(runs.diagnose(line)[0], "coverage")

    def test_excluding_the_lockfile_leaves_nothing_to_warn_about(self):
        self.assertEqual(annotations(static_review(["**/Cargo.lock"])), [])

    def test_failed_model_requests_are_still_reported(self):
        [line] = annotations({"models": {"main": {"failed_requests": 1, "requests": 2, "errors": ["HTTP 401"]}}})
        self.assertIn("main: 1/2 model requests failed (HTTP 401)", line)
        self.assertEqual(runs.diagnose(line)[0], "key")


if __name__ == "__main__":
    unittest.main()
