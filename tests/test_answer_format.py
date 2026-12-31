"""Without response_format only the prompt asks for JSON, and a model may write something around the answer.

The DeepSeek models of OpenCode Go refuse response_format, so for them the prompt is the only way.
"""
import json
from unittest import TestCase, main
from unittest.mock import patch

from codemurphy import evaluator
from codemurphy.approval import _answers
from codemurphy.causes import diagnose
from codemurphy.changelog import ask_model
from codemurphy.factcheck import confirm
from codemurphy.panel_api import PanelError
from codemurphy.providers import ModelError, Reply
from codemurphy.review import run_review
import test_changelog
import test_opencode_go
from test_review_stages import added, config, finding


def written(data):
    """The same answer, as models write it."""
    text = json.dumps(data, indent=2)
    return {"alone": text, "fence": f"```json\n{text}\n```", "sentence before": f"Here is my answer:\n\n{text}",
            "sentence after": f"{text}\n\nEvery line was checked.",
            "fence in a text": f"The answer:\n\n```json\n{text}\n```\nEvery line was checked."}


NOT_ONE_OBJECT = ("No defects found.", "[]", '{"findings":[', '{"findings":[]}\n{"findings":[]}', "{" * 5000)


class AnswerFormatTests(TestCase):
    def review(self, *answers):
        replies = iter(answers)
        return run_review(config(two=True), [added("a.ts", "const a = 1;")],
                          provider=lambda *args, **options: Reply(next(replies), 10, 5))

    def test_the_review_and_the_second_look_read_only_the_object(self):
        proposed = written({"findings": [finding()]})
        confirmed = written({"confirmed": [{"id": "a", "quote": "const a = 1;"}], "refuted": []})
        for style in proposed:
            report = self.review(proposed[style], confirmed[style])
            with self.subTest(style=style):
                self.assertEqual([x["title"] for x in report["findings"]], ["Wrong value"])

    def test_an_answer_that_is_not_one_object_is_still_refused(self):
        for text in NOT_ONE_OBJECT:
            with self.subTest(text=text[:30]):
                [error] = self.review(text)["models"]["main"]["errors"]
                self.assertEqual(diagnose(error)[0], "format")
                for read in (_answers, self.changelog):
                    with self.assertRaises(ModelError):
                        read(text)
                with self.assertRaises(PanelError):
                    evaluator.parse(text, {"F1"})

    def changelog(self, text):
        with patch("codemurphy.changelog.call", return_value=Reply(text, 10, 5)):
            return ask_model(test_opencode_go.go_model(), "feat: x", "", None, "", test_changelog.RULES, 5)

    def test_the_other_readers_do_the_same(self):
        line = {"internal": False, "keep": False, "text": test_changelog.GOOD, "reason": "missing"}
        threads = {"threads": [{"id": "T1", "addressed": True, "reason": "Fixed."}]}
        verdicts = {"items": [{"id": "F1", "verdict": "correct", "usefulness": 4, "reason": "x"}], "summary": "ok"}
        for style in written({}):
            with self.subTest(style=style):
                self.assertEqual(self.changelog(written(line)[style]), line)
                self.assertEqual(_answers(written(threads)[style]), {"T1": (True, "Fixed.")})
                self.assertEqual(evaluator.parse(written(verdicts)[style], {"F1"})[0]["F1"]["usefulness"], 4)

    def test_the_second_look_may_leave_out_the_empty_list(self):
        self.assertEqual(confirm({"confirmed": []}, {}, None), ([], [], set()))
        self.assertEqual(confirm({"refuted": []}, {}, None), ([], [], set()))


if __name__ == "__main__":
    main()
