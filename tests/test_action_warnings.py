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
from codemurphy.providers import Reply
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


def model_review(*paths):
    config = {"models": [{"id": "m", "provider": "openai-compatible", "model": "x"}], "review": {"include": ["apps/**"]}}
    files = [parse_patch(path, "@@ -0,0 +1 @@\n+x = 1", 1) for path in paths]
    return run_review(load_config(config), files, provider=lambda *a, **k: Reply('{"findings": []}', 1, 1))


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

    def test_a_pr_outside_the_include_rules_is_explained_and_diagnosed(self):
        [line] = annotations(model_review("desktop/app.rs", "desktop/lib.rs"))
        self.assertTrue(line.startswith("::warning title=CodeMurphy::No reviewable files: none of the 2 changed files"), line)
        self.assertEqual(runs.diagnose(line)[0], "scope")

    def test_one_reviewable_file_or_a_static_check_leaves_nothing_to_warn_about(self):
        self.assertEqual(annotations(model_review("desktop/app.rs", "apps/x.ts")), [])
        self.assertEqual(annotations(static_review(["**"])), [])

    def test_a_withheld_approval_is_explained_and_diagnosed(self):
        report = {"verification": {"unresolved_ids": ["a", "b"]}, "findings": []}
        [line] = annotations(report)
        self.assertTrue(line.startswith("::warning title=CodeMurphy::Approval withheld: 2 serious finding(s)"), line)
        self.assertEqual(runs.diagnose(line)[0], "unconfirmed")
        # With a confirmed finding the verdict is a request for changes, so nothing was withheld.
        self.assertEqual(annotations({**report, "findings": [{"id": "c"}]}), [])

    def test_a_verifier_that_did_not_answer_is_the_reason_and_not_its_findings(self):
        [line] = annotations({"verification": {"reviewer": "check", "requests": 4, "failed_requests": 1,
                                               "errors": ["HTTP 504"], "unresolved_ids": ["a"]}, "findings": []})
        self.assertIn("check: 1/4 model requests failed (HTTP 504)", line)
        self.assertEqual(runs.diagnose(line)[0], "provider")

    def test_failed_model_requests_are_still_reported(self):
        [line] = annotations({"models": {"main": {"failed_requests": 1, "requests": 2, "errors": ["HTTP 401"]}}})
        self.assertIn("main: 1/2 model requests failed (HTTP 401)", line)
        self.assertEqual(runs.diagnose(line)[0], "key")


if __name__ == "__main__":
    unittest.main()
