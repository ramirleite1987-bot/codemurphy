import json
import unittest

from codemurphy.cli import _status
from codemurphy.config import load_config
from codemurphy.diff import parse_patch, scan_coverage, scan_lines
from codemurphy.providers import Reply
from codemurphy.review import run_review

# Fake value with the shape of a GitHub token; it is not a credential.
TOKEN = "ghp_" + "A1b2C3d4" * 5


def added(path, lines):
    return parse_patch(path, f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + x for x in lines))


def big_file(path, count):
    return added(path, [f"value_{i} = compute({i})  # filler line for the diff budget" for i in range(count)])


class StaticScanTests(unittest.TestCase):
    def setUp(self):
        # Small model budget: the first file alone uses all of it.
        self.config = load_config({"review": {"chunk_chars": 2000, "max_diff_chars": 4000, "max_batches": 2}})
        self.files = [big_file("lib/first.py", 200), added("lib/late.py", [f'token = "{TOKEN}"'])]

    def test_credential_beyond_the_model_budget_is_still_found(self):
        report = run_review(self.config, self.files, static_only=True)
        self.assertEqual([(x["path"], x["line"]) for x in report["findings"]], [("lib/late.py", 1)])
        self.assertNotIn(TOKEN, json.dumps(report))

    def test_static_only_is_not_partial_because_of_model_budgets(self):
        report = run_review(self.config, self.files, static_only=True)
        coverage = report["coverage"]
        self.assertFalse(coverage["partial"])
        self.assertEqual(coverage["reviewed_lines"], coverage["eligible_lines"])
        self.assertEqual(coverage["batches"], 0)
        self.assertEqual(_status(report, None, [], report["findings"]), 0)

    def test_model_review_still_reports_the_budget_and_scans_everything(self):
        def provider(model, system, data, timeout):
            return Reply(json.dumps({"findings": []}), 10, 2)
        cfg = load_config({"models": [{"id": "m", "model": "fake", "api_key_env": None}],
                           "review": {"chunk_chars": 2000, "max_diff_chars": 4000, "max_batches": 2}})
        report = run_review(cfg, self.files, provider=provider)
        self.assertTrue(report["coverage"]["partial"])
        self.assertEqual(_status(report, None, ["m"], report["findings"]), 2)
        self.assertEqual([x["path"] for x in report["candidates"]["static"]], ["lib/late.py"])

    def test_line_longer_than_a_batch_is_scanned(self):
        long_line = "x = 1; " * 400 + f'api_key = "{TOKEN}"'
        cfg = load_config({"review": {"chunk_chars": 512}})
        report = run_review(cfg, [added("bundle.js", [long_line])], static_only=True)
        self.assertEqual(len(report["findings"]), 1)

    def test_excluded_files_are_not_scanned(self):
        cfg = load_config({"review": {"exclude": ["fixtures/**"]}})
        files = [added("fixtures/keys.txt", [f'token = "{TOKEN}"'])]
        self.assertEqual(scan_lines(files, cfg), ())
        self.assertEqual(scan_coverage(files, cfg)["excluded_files"], 1)
        self.assertEqual(run_review(cfg, files, static_only=True)["findings"], [])

    def test_truncated_patch_is_still_partial_in_static_mode(self):
        file = parse_patch("api.py", "@@ -1 +1,2 @@\n-old\n+new", expected=3)
        report = run_review(load_config(), [file], static_only=True)
        self.assertTrue(report["coverage"]["partial"])
        self.assertEqual(report["coverage"]["omitted_lines"], 1)


if __name__ == "__main__":
    unittest.main()
