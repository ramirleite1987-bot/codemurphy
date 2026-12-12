import unittest

from codemurphy.benchmark import evaluate, load_suite
from codemurphy.cli import _bench_markdown
from codemurphy.config import load_config
from codemurphy.providers import Reply


class BenchmarkReportTests(unittest.TestCase):
    def setUp(self):
        self.suite = load_suite("examples/benchmark/suite.json")

    def baseline(self, cases, timings):
        return {"suite": self.suite.id, "suite_sha256": self.suite.sha256, "cases": cases,
                "measurements": {key: {"latency_ms": ms} for key, ms in timings.items()}}

    def test_offline_table_compares_the_intersection_and_hides_partial_p95(self):
        false_alarm = {"path": "README.md", "side": "RIGHT", "line": 2,
                       "category": "clarity", "title": "Unclear wording"}
        first = self.baseline({"credential": [], "clean": [false_alarm, false_alarm], "contract": []},
                              {"credential": 11, "contract": 999})
        second = self.baseline({"credential": [], "clean": []}, {"credential": 0, "clean": 23})
        result = evaluate(self.suite, load_config(), static_only=True,
                          baselines={"first": first, "second": second})
        report = _bench_markdown(result)
        self.assertIn("Common completed cases: 2/8.", report)
        self.assertIn("| first | 3/8 | 0/2/1 | 1/1 | 0.0% | 0.0% | 0.0% (0/3) |", report)
        self.assertIn("| second | 2/8 | 0/0/1 | 0/1 | — | 0.0% | 0.0% (0/3) |", report)
        self.assertIn("| — (1/2) |", report)
        self.assertIn("| 23 ms (2/2) |", report)

    def test_no_common_cases_have_no_quality_or_timing_claims(self):
        result = evaluate(self.suite, load_config(), static_only=True,
                          baselines={"missing": self.baseline({}, {})})
        report = _bench_markdown(result)
        self.assertIn("No common completed cases", report)
        self.assertIn("| missing | 0/8 |", report)
        self.assertNotIn("%", report)
        self.assertNotIn("0/0", report)

    def test_published_primary_is_highlighted_and_missing_clean_sample_is_undefined(self):
        cfg = load_config({"models": [{"id": "stub", "model": "stub", "api_key_env": None}]})
        result = evaluate(self.suite, cfg, provider=lambda *args: Reply('{"findings":[]}', 5, 1),
                          baselines={"other": self.baseline({"credential": []}, {})})
        report = _bench_markdown(result)
        self.assertIn("| **published-primary** | 8/8 | 1/0/0 | — | 100.0% |", report)
        self.assertIn("| — (0/1) |", report)
