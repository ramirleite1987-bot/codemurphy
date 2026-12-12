import json
import unittest

from codemurphy.config import ConfigError, load_config
from codemurphy.github import publish, snapshot
from codemurphy.providers import Reply
from codemurphy.review import run_review
from test_github import BASE, PREFIX, REPO, FakeGitHub, changed, compare_path, comparison, formal_config, pull


class SuggestionTests(unittest.TestCase):
    def review(self, replacement, *, approve=True, enabled=True, left=False, formal=True,
               skip=False, original="    return total / count"):
        raw = formal_config(github_suggestions=enabled, verify_paths=["other/**"] if skip else [])
        for model in raw["models"]:
            model["json_schema"] = True
        cfg = load_config(raw)
        file = {**changed(), "patch": "@@ -1 +1 @@\n-    return 0\n+" + original, "deletions": 1}
        api = FakeGitHub({PREFIX: pull(), compare_path(BASE): comparison(BASE, [file]),
                          PREFIX + "/reviews?per_page=100&page=1": [],
                          PREFIX + "/comments?per_page=100&page=1": []})
        pr = snapshot(api, REPO, 5, pinned_diff=True)

        def provider(model, system, data, timeout, *, schema):
            if model.id == "main":
                fields = schema["properties"]["findings"]["items"]["properties"]
                self.assertEqual("replacement" in fields, enabled)
                item = {"path": "x.py", "side": "LEFT" if left else "RIGHT", "line": 1,
                        "quote": "return 0" if left else pr.files[0].lines[1].text.strip(),
                        "category": "correctness", "severity": "high", "confidence": .96,
                        "title": "Zero items", "detail": "An empty set divides by zero.",
                        "suggestion": "Guard the division.", "replacement": replacement}
                return Reply(json.dumps({"findings": [item]}), 8, 4)
            fields = schema["properties"]["confirmed"]["items"]["properties"]
            self.assertEqual("approve_replacement" in fields, enabled)
            [candidate] = json.loads(data)["candidates"]
            row = {"id": candidate["id"], "quote": candidate["evidence"], "approve_replacement": approve}
            return Reply(json.dumps({"confirmed": [row]}), 6, 3)

        report = run_review(cfg, pr.files, provider=provider, formal=formal)
        publish(api, pr, report, cfg, publisher="review-bot",
                review_mode="approve-reject" if formal else "comment")
        [post] = [b for _, b in api.calls if b]
        body = "\n".join(comment["body"] for comment in post["comments"])
        self.assertIn("Guard the division", body)
        return body, report

    def test_verified_one_line_patch_has_an_explicit_approval(self):
        code = "    return total / count if count else 0"
        for formal in (True, False):
            body, report = self.review(code, formal=formal)
            self.assertIn("\n```suggestion\n" + code + "\n```\n", body)
            self.assertEqual(report["findings"][0]["replacement"], code)
        for options in ({"left": True}, {"enabled": False}, {"approve": False},
                        {"approve": 1}, {"approve": "yes"}, {"formal": False, "skip": True}):
            with self.subTest(options=options):
                body, report = self.review(code, **options)
                self.assertNotIn("```suggestion", body)
                self.assertNotIn("replacement", report["findings"][0])

    def test_bad_code_never_suppresses_the_underlying_finding(self):
        token = "ghp_" + "Abcd" * 10
        for code in (None, 5, "   ", "    return total / count", "    return 1\n# more",
                     "    return 1\r# more", "    ```", "    <!-- codemurphy:abc -->", "    [REDACTED]",
                     "    " + token, "    \u202eabc", "    " + "x" * 501, "return 42"):
            with self.subTest(code=code):
                body, report = self.review(code)
                self.assertNotIn("```suggestion", body)
                self.assertNotIn("replacement", report["candidates"]["main"][0])
                self.assertNotIn(token, json.dumps(report))
        body, _ = self.review("    return 0", original="    return '" + token + "'")
        self.assertNotIn("```suggestion", body)

    def test_opt_in_requires_verifier(self):
        for raw in (formal_config(verify=False, github_suggestions=True), formal_config(github_suggestions=1)):
            with self.assertRaisesRegex(ConfigError, "github_suggestions"):
                load_config(raw)
