import json
import unittest

from codemurphy.benchmark import Case, Suite, evaluate
from codemurphy.config import ConfigError, load_config
from codemurphy.diff import parse_patch
from codemurphy.providers import Reply
from codemurphy.render import markdown
from codemurphy.review import config_fingerprint, publication_findings, run_review


class AdaptiveVerificationTests(unittest.TestCase):
    models = [{"id": key, "model": key, "api_key_env": None} for key in ("primary", "critic")]

    def setUp(self):
        self.cfg = load_config({"models": self.models,
                                "review": {"verify_with": "critic", "verify_paths": ["billing/**"]}})
        self.patch = parse_patch("stats/job.py", "@@ -0,0 +1 @@\n+run()")
        self.calls = []

    def provider(self, model, system, data, timeout):
        payload = json.loads(data)
        if "candidates" in payload:
            self.calls.append("verification")
            return Reply('{"confirmed":[]}', 8, 2)
        self.calls.append(model.id)
        item = {"path": "stats/job.py", "side": "RIGHT", "line": 1, "quote": "run()",
                "category": "correctness", "severity": "medium", "confidence": .95,
                "title": "Missing job ID" if model.id == "primary" else "Unexpected report format",
                "detail": "Calling run() without an ID repeats the whole job.", "suggestion": "Pass the job ID."}
        return Reply(json.dumps({"findings": [item]}), 15, 9)

    def test_no_match_saves_verifier_call_and_keeps_shadow_out_of_publication(self):
        report = run_review(self.cfg, [self.patch], mode="compare", provider=self.provider)
        self.assertCountEqual(self.calls, ["primary", "critic"])
        self.assertIsNone(report["verification"])
        self.assertEqual(report["verification_skipped"], "no_matching_paths")
        self.assertIn("review.verify_paths", markdown(report, summary=True))
        self.assertEqual(len(report["candidates"]["critic"]), 1)
        for findings in (report["findings"], publication_findings(report), publication_findings(report, "combined")):
            self.assertEqual([issue["sources"] for issue in findings], [["primary"]])

    def test_formal_verdict_always_requires_verification_even_for_unmatched_files(self):
        report = run_review(self.cfg, [self.patch], provider=self.provider, formal=True)
        self.assertEqual(self.calls, ["primary", "verification"])
        self.assertEqual(report["verification"]["checked"], 1)
        self.assertFalse(report.get("verification_skipped"))
        self.assertEqual(publication_findings(report), [])

    def test_matching_current_or_previous_path_protects_all_primary_findings(self):
        for path, old in (("billing/a.py", None), ("other/a.py", "billing/a.py")):
            with self.subTest(path=path):
                extra = parse_patch(path, "@@ -0,0 +1 @@\n+other()", previous_path=old)
                report = run_review(self.cfg, [self.patch, extra], provider=self.provider)
                self.assertEqual(report["verification"]["checked"], 1)
                self.assertEqual(report["findings"], [])

    def test_benchmark_tracks_adaptive_decision_and_primary_findings(self):
        case = Case("stats", (self.patch,), (), ())
        report = evaluate(Suite("adaptive", "a" * 64, (case,)), self.cfg, provider=self.provider)
        self.assertEqual(report["inputs"]["stats"]["verification_skipped"], "no_matching_paths")
        self.assertNotIn("combined", report["candidates"])
        self.assertEqual(report["candidates"]["published-primary"]["common"]["fp"], 1)
        self.assertCountEqual(self.calls, ["primary", "critic"])

    def test_empty_policy_verifies_everywhere_and_nonempty_requires_a_verifier(self):
        default = load_config({"models": self.models, "review": {"verify_with": "critic"}})
        empty = load_config({"models": self.models, "review": {"verify_with": "critic", "verify_paths": []}})
        self.assertEqual(config_fingerprint(default), config_fingerprint(empty))
        self.assertNotEqual(config_fingerprint(default), config_fingerprint(self.cfg))
        self.assertEqual(run_review(empty, [self.patch], provider=self.provider)["verification"]["checked"], 1)
        with self.assertRaisesRegex(ConfigError, "verify_with"):
            load_config({"models": self.models, "review": {"verify_paths": ["billing/**"]}})
        for bad in ("billing/**", [""], [3], ["a"] * 31):
            with self.assertRaises(ConfigError):
                load_config({"models": self.models, "review": {"verify_with": "critic", "verify_paths": bad}})
