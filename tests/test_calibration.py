from contextlib import closing, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from codemurphy.cli import main
from codemurphy.config import load_config
from codemurphy.diff import parse_patch
from codemurphy.history import calibrate, feedback, metrics, record
from codemurphy.providers import Reply
from codemurphy.review import run_review


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "history.sqlite3"
        self.raw = {"models": [{"id": "primary", "model": "fixture", "api_key_env": None}]}
        self.config = load_config(self.raw)
        self.repo = "team/billing"

    def sample(self, i, confidence, verdict, *, severity="medium", repo=None, config=None, mode="primary",
               extra_files=()):
        text = f"persist(row_{i})"
        issue = {"path": "private/job.py", "side": "RIGHT", "line": 1, "quote": text,
                 "category": "correctness", "severity": severity, "confidence": confidence,
                 "title": "Retry duplicates a ledger entry", "detail": "A timeout triggers a retry.",
                 "suggestion": "Deduplicate by transaction ID."}
        files = [parse_patch(issue["path"], "@@ -0,0 +1 @@\n+" + text), *extra_files]
        report = run_review(config or self.config, files,
                            provider=lambda *args: Reply(json.dumps({"findings": [issue]}), 50, 30),
                            mode=mode, source={"repo": repo or self.repo})
        record(self.db, report)
        identifier = report["run_id"], report["findings"][0]["id"]
        if verdict:
            feedback(self.db, *identifier, verdict)
        return identifier

    def populate(self):
        for i in range(3):
            self.sample(i, .75, "false-positive")
            self.sample(i + 3, .90, "useful")

    def test_cli_suggests_smallest_threshold_without_changing_config_or_votes(self):
        self.populate()
        self.sample(10, .71, "useful", repo="team/analytics")
        self.sample(11, .71, "useful", config=replace(self.config, files=("contract.md",)))
        self.sample(12, .71, "useful", mode="compare")
        gateway = replace(self.config.models[0], base_url="http://localhost:11434/v1")
        self.sample(13, .71, "useful", config=replace(self.config, models=(gateway,)))
        config = self.db.with_suffix(".json")
        config.write_text(json.dumps(self.raw))
        before = metrics(self.db)
        with redirect_stdout(StringIO()) as out:
            code = main(["calibrate", "--db", str(self.db), "--repo", self.repo, "--config", str(config)])
        self.assertEqual(code, 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["proposal"], {"review": {"min_confidence": .76}})
        self.assertEqual(result["false_positives_removed"], 3)
        self.assertEqual(result["findings"], 6)
        self.assertEqual(json.loads(config.read_text()), self.raw)
        self.assertEqual(metrics(self.db), before)
        for fragment in (b"private/job.py", b"persist(row_", b"Deduplicate by", b"localhost"):
            self.assertNotIn(fragment, self.db.read_bytes())

    def test_non_false_positives_and_serious_findings_are_protected(self):
        self.populate()
        for verdict in ("useful", "duplicate", "uncertain", None):
            with self.subTest(verdict=verdict):
                ids = self.sample(10, .75, verdict)
                self.assertIsNone(calibrate(self.db, self.repo, self.config)["proposal"])
                feedback(self.db, *ids, "false-positive")
                self.assertIsNotNone(calibrate(self.db, self.repo, self.config)["proposal"])
        self.sample(11, .71, "false-positive", severity="high")
        self.assertIsNone(calibrate(self.db, self.repo, self.config)["proposal"])

    def test_replays_do_not_create_enough_distinct_inputs(self):
        for i in range(5):
            self.sample(0, .74, "false-positive")
            self.sample(i + 1, .85, "useful")
        result = calibrate(self.db, self.repo, self.config)
        self.assertIsNone(result["proposal"])
        self.assertEqual(result["false_positives_removed"], 0)
        self.assertEqual(result["recurring_false_positives"], [])
        self.assertIsNone(calibrate(self.db, "team/empty", self.config)["proposal"])

    def test_recurring_false_positives_match_only_the_finding_path_and_follow_updated_votes(self):
        cfg = replace(self.config, rules=((("other/**",), "Other rule"), (("private/**",), "Private rule")))
        other = parse_patch("other/job.py", "@@ -0,0 +1 @@\n+other()")
        for i in range(3):
            ids = self.sample(i, .74, "false-positive", config=cfg, extra_files=(other,))
        result = calibrate(self.db, self.repo, cfg)
        self.assertIsNone(result["proposal"])
        self.assertEqual(result["recurring_false_positives"], [
            {"category": "correctness", "inputs": 3, "rules": [{"index": 2, "inputs": 3}]}])
        for fragment in (b"private/job.py", b"private/**", b"Private rule"):
            self.assertNotIn(fragment, self.db.read_bytes())
        feedback(self.db, *ids, "useful")
        self.assertEqual(calibrate(self.db, self.repo, cfg)["recurring_false_positives"], [])

    def test_older_scores_without_topics_are_still_used_for_thresholds(self):
        self.populate()
        result = calibrate(self.db, self.repo, self.config)
        self.assertEqual(result["recurring_false_positives"], [
            {"category": "correctness", "inputs": 3, "rules": []}])
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DROP TABLE finding_topics")
        legacy = calibrate(self.db, self.repo, self.config)
        self.assertEqual(legacy["proposal"], result["proposal"])
        self.assertEqual(legacy["recurring_false_positives"], [])

    def test_import_ignores_untrusted_category_text_and_non_integer_indexes(self):
        report = run_review(self.config, [], source={"repo": self.repo})
        issue = {"id": "1", "sources": ["primary"], "path": "job.py", "severity": "medium",
                 "confidence": .72, "category": "correctness"}
        report["findings"] = [issue, {**issue, "id": "2", "category": "untrusted category text"}]
        report["context_trace"] = [{"rules": [
            {"index": index, "matched_paths": ["job.py"]} for index in (True, 0, 3, 3, 11, "untrusted rule text")
        ]}]
        record(self.db, report)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT category, rule_indexes FROM finding_topics").fetchall(),
                             [("correctness", "[3]")])
        self.assertNotIn(b"untrusted", self.db.read_bytes())

    def test_useful_inputs_must_be_distinct_and_threshold_preserves_equal_score(self):
        for i in range(3):
            self.sample(i, .759, "false-positive")
            self.sample(3, .76, "useful")
        result = calibrate(self.db, self.repo, self.config)
        self.assertEqual(result["status"], "insufficient_useful_inputs")
        self.assertIsNone(result["proposal"])
        for i in (4, 5):
            self.sample(i, .76, "useful")
        result = calibrate(self.db, self.repo, self.config)
        self.assertEqual(result["proposal"], {"review": {"min_confidence": .76}})
