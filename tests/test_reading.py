"""What the GitHub command reads before it calls a model."""
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

import test_notice

READERS = ("github_refs", "recent_comments", "own_texts", "github_repository")
OPTIONS = {"learn_from_replies": True, "reuse_unchanged": True,
           "models": ({"id": "m", "provider": "openai-compatible", "model": "x", "api_key_env": "OPENAI_API_KEY"},)}


class ReadingTests(TestCase):
    run_cli = test_notice.NoticeTests.run_cli

    def test_nothing_to_review_means_nothing_else_to_read(self):
        options = {**OPTIONS, "include": ["apps/**"], "context": {"files": ["AGENTS.md"], "explore": True}}
        with patch.multiple("codemurphy.cli", **{name: lambda *a, name=name, **k: self.fail(name) for name in READERS}), \
                patch("codemurphy.cli.approval_gate.judge", side_effect=AssertionError("judge")):
            code, report, reviews, notices = self.run_cli(**options)
        self.assertEqual((code, reviews, len(notices), report["warnings"]), (2, [], 1, []))

    def test_what_does_not_depend_on_each_other_is_read_at_the_same_time(self):
        together = Barrier(3, timeout=10)

        def reader(answer):
            def read(*args, **kwargs):
                together.wait()  # Breaks when the three are read one after another.
                return answer
            return read
        with patch.multiple("codemurphy.cli", github_refs=reader(((), ["a context warning"])),
                            recent_comments=reader([]), own_texts=reader([])):
            code, report, reviews, _ = self.run_cli(**OPTIONS)
        self.assertEqual((code, [review["event"] for review in reviews]), (0, ["APPROVE"]))
        self.assertEqual(report["warnings"][0], "a context warning")
