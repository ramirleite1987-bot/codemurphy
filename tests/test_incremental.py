import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from codemurphy.cli import main
from codemurphy.config import load_config
from codemurphy.github import (GitHubError, changed_since, finding_fingerprint, last_reviewed_head, publish,
                               scope_to, snapshot)
from codemurphy.diff import parse_patch
from codemurphy.review import run_review

from test_github import BASE, HEAD, PREFIX, REPO, FakeGitHub, pull

OLD = "c" * 40
BOT = "github-actions[bot]"
REVIEWS = PREFIX + "/reviews?per_page=100&page=1"
COMMENTS = PREFIX + "/comments?per_page=100&page=1"
FILES = PREFIX + "/files?per_page=100&page=1"
DELTA = f"/repos/{REPO}/compare/{OLD}...{HEAD}"
SECRET = '@@ -0,0 +1 @@\n+CLIENT_SECRET = "synthetic_credential_for_gate_fixture"'


class RaisingGitHub(FakeGitHub):
    def request(self, path, body=None, *, method=None):
        value = self.responses.get(path)
        if isinstance(value, Exception):
            self.calls.append((path, body))
            raise value
        return super().request(path, body, method=method)


def review(head, login=BOT, commit=None):
    return {"user": {"login": login}, "state": "COMMENTED", "commit_id": commit or head,
            "body": f"summary\n<!-- codemurphy:{BASE}:{head} -->"}


def entry(path, patch=SECRET):
    return {"filename": path, "additions": 1, "deletions": 0, "patch": patch}


def delta(*files, status="ahead", merge=OLD):
    return {"status": status, "merge_base_commit": {"sha": merge}, "files": list(files)}


def finding(path="x.py", line=1, category="security"):
    return {"path": path, "line": line, "side": "RIGHT", "category": category, "severity": "high",
            "title": "Hardcoded credential", "detail": "A secret is committed.", "suggestion": "Use a secret store.",
            "sources": ["static"], "citations": []}


class LastReviewedHeadTests(TestCase):
    def pr(self):
        return snapshot(FakeGitHub({PREFIX: pull(), FILES: [entry("x.py")]}), REPO, 5)

    def test_latest_matching_publisher_review_wins(self):
        api = FakeGitHub({REVIEWS: [review("d" * 40), review(OLD), review("e" * 40, login="spoof")]})
        self.assertEqual(last_reviewed_head(api, self.pr(), BOT), OLD)

    def test_marker_must_match_the_commit_github_recorded(self):
        api = FakeGitHub({REVIEWS: [review(OLD, commit="d" * 40)]})
        self.assertIsNone(last_reviewed_head(api, self.pr(), BOT))

    def test_no_review_means_no_baseline(self):
        self.assertIsNone(last_reviewed_head(FakeGitHub({REVIEWS: []}), self.pr(), BOT))


class ChangedSinceTests(TestCase):
    def setUp(self):
        self.pr = snapshot(FakeGitHub({PREFIX: pull(), FILES: [entry("x.py")]}), REPO, 5)

    def test_fast_forward_returns_current_and_previous_paths(self):
        api = FakeGitHub({DELTA: delta({"filename": "new.py", "previous_filename": "old.py"}, {"filename": "y.py"})})
        self.assertEqual(changed_since(api, self.pr, OLD), {"new.py", "old.py", "y.py"})

    def test_same_head_has_nothing_new(self):
        api = FakeGitHub({})
        self.assertEqual(changed_since(api, self.pr, HEAD), frozenset())
        self.assertEqual(api.calls, [])

    def test_rewritten_or_oversized_history_falls_back_to_full_review(self):
        cases = (delta(status="diverged", merge="d" * 40), delta(status="behind"),
                 delta(*({"filename": f"{i}.py"} for i in range(300))), GitHubError("missing", 404),
                 GitHubError("unrelated", 422))
        for response in cases:
            with self.subTest(response=response if isinstance(response, Exception) else response["status"]):
                self.assertIsNone(changed_since(RaisingGitHub({DELTA: response}), self.pr, OLD))

    def test_other_api_errors_are_not_hidden(self):
        with self.assertRaises(GitHubError):
            changed_since(RaisingGitHub({DELTA: GitHubError("server", 500)}), self.pr, OLD)

    def test_invalid_compare_payload_is_rejected(self):
        with self.assertRaisesRegex(GitHubError, "compare"):
            changed_since(FakeGitHub({DELTA: delta({"filename": 7})}), self.pr, OLD)

    def test_scope_keeps_renamed_files_by_either_path(self):
        pr = snapshot(FakeGitHub({PREFIX: pull(count=3), FILES: [
            entry("x.py"), entry("y.py"), {**entry("z.py"), "previous_filename": "w.py", "status": "renamed"}]}),
            REPO, 5)
        self.assertEqual([f.path for f in scope_to(pr, {"y.py", "w.py"}).files], ["y.py", "z.py"])


class FingerprintTests(TestCase):
    def test_moving_the_same_code_keeps_the_identity(self):
        before = [parse_patch("x.py", '@@ -0,0 +1 @@\n+token = load("prod")', 1)]
        after = [parse_patch("x.py", '@@ -0,0 +1,3 @@\n+import os\n+\n+token  =  load("prod")', 3)]
        self.assertEqual(finding_fingerprint(finding(line=1), before), finding_fingerprint(finding(line=3), after))

    def test_category_and_code_distinguish_findings(self):
        files = [parse_patch("x.py", '@@ -0,0 +1,2 @@\n+token = load("prod")\n+retry = forever()', 2)]
        prints = {finding_fingerprint(finding(line=1), files), finding_fingerprint(finding(line=2), files),
                  finding_fingerprint(finding(line=1, category="correctness"), files)}
        self.assertEqual(len(prints), 3)

    def test_trivial_lines_include_the_line_number(self):
        files = [parse_patch("x.py", "@@ -0,0 +1,2 @@\n+}\n+}", 2)]
        self.assertNotEqual(finding_fingerprint(finding(line=1), files), finding_fingerprint(finding(line=2), files))


class DedupPublicationTests(TestCase):
    def fixture(self, comments=()):
        api = FakeGitHub({PREFIX: pull(), FILES: [entry("x.py", '@@ -0,0 +1 @@\n+token = load("prod")')],
                          REVIEWS: [], COMMENTS: list(comments)})
        pr = snapshot(api, REPO, 5)
        report = run_review(load_config(), pr.files, static_only=True)
        report["findings"] = [finding()]
        return api, pr, report

    def posted(self, api):
        return [body for _, body in api.calls if body is not None]

    def test_new_comments_carry_a_fingerprint(self):
        api, pr, report = self.fixture()
        self.assertEqual(publish(api, pr, report, load_config(), publisher=BOT, scope="combined"), "posted")
        [body] = self.posted(api)
        self.assertIn(f"<!-- codemurphy-finding:{finding_fingerprint(finding(), pr.files)} -->",
                      body["comments"][0]["body"])

    def test_already_posted_findings_are_omitted(self):
        api, pr, report = self.fixture()
        mark = f"<!-- codemurphy-finding:{finding_fingerprint(finding(), pr.files)} -->"
        api.responses[COMMENTS] = [{"user": {"login": BOT}, "body": "old\n\n" + mark}]
        self.assertEqual(publish(api, pr, report, load_config(), publisher=BOT, scope="combined"), "posted")
        [body] = self.posted(api)
        self.assertEqual(body["comments"], [])
        self.assertIn("Omitted 1 finding(s) already posted", body["body"])

    def test_skip_empty_posts_nothing_when_every_finding_is_a_repeat(self):
        api, pr, report = self.fixture()
        mark = f"<!-- codemurphy-finding:{finding_fingerprint(finding(), pr.files)} -->"
        api.responses[COMMENTS] = [{"user": {"login": BOT}, "body": mark}]
        self.assertIn("already posted", publish(api, pr, report, load_config(), publisher=BOT, scope="combined", skip_empty=True))
        self.assertEqual(self.posted(api), [])

    def test_fingerprints_from_other_authors_are_ignored(self):
        api, pr, report = self.fixture()
        mark = f"<!-- codemurphy-finding:{finding_fingerprint(finding(), pr.files)} -->"
        api.responses[COMMENTS] = [{"user": {"login": "someone"}, "body": mark}]
        publish(api, pr, report, load_config(), publisher=BOT, scope="combined")
        self.assertEqual(len(self.posted(api)[0]["comments"]), 1)


class IncrementalCliTests(TestCase):
    def run_cli(self, api, *flags):
        output, error = StringIO(), StringIO()
        with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture"}), \
             patch("codemurphy.cli.GitHub", return_value=api), redirect_stdout(output), redirect_stderr(error):
            code = main(["github", "--repo", REPO, "--pr", "5", "--static-only", "--format", "json",
                         "--publisher-login", BOT, *flags])
        return code, output.getvalue(), error.getvalue()

    def fixture(self, reviews, compare):
        return RaisingGitHub({PREFIX: pull(count=2), FILES: [entry("x.py"), entry("y.py")],
                              REVIEWS: list(reviews), COMMENTS: [], DELTA: compare})

    def test_reviews_only_files_changed_since_the_last_review(self):
        api = self.fixture([review(OLD)], delta({"filename": "y.py"}))
        code, out, _ = self.run_cli(api, "--publish", "--incremental")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["incremental"], {"mode": "delta", "since": OLD, "files": 1, "unchanged_files": 1})
        self.assertEqual({f["path"] for f in report["findings"]}, {"y.py"})
        [body] = [b for _, b in api.calls if b is not None]
        self.assertEqual([c["path"] for c in body["comments"]], ["y.py"])
        self.assertIn("Incremental review since", body["body"])

    def test_force_push_falls_back_to_a_full_review(self):
        api = self.fixture([review(OLD)], delta(status="diverged", merge="d" * 40))
        code, out, _ = self.run_cli(api, "--publish", "--incremental")
        report = json.loads(out)
        self.assertEqual(report["incremental"]["mode"], "full")
        self.assertEqual({f["path"] for f in report["findings"]}, {"x.py", "y.py"})

    def test_first_review_is_full(self):
        api = self.fixture([], delta())
        _, out, _ = self.run_cli(api, "--publish", "--incremental")
        self.assertEqual(json.loads(out)["incremental"]["reason"], "no earlier CodeMurphy review")
        self.assertNotIn(DELTA, [path for path, _ in api.calls])

    def test_push_outside_the_pr_files_is_skipped(self):
        api = self.fixture([review(OLD)], delta({"filename": "README.md"}))
        code, out, _ = self.run_cli(api, "--publish", "--incremental")
        self.assertEqual(code, 0)
        self.assertIn("No PR files changed", json.loads(out)["skipped"])
        self.assertTrue(all(body is None for _, body in api.calls))

    def test_incremental_requires_comment_publication_without_a_gate(self):
        for flags in (["--incremental"], ["--publish", "--incremental", "--fail-on", "high"],
                      ["--publish", "--incremental", "--review-mode", "approve-reject"]):
            with self.subTest(flags=flags):
                api = self.fixture([], delta())
                code, _, error = self.run_cli(api, *flags)
                self.assertEqual(code, 2)
                self.assertIn("--incremental", error)
                self.assertEqual(api.calls, [])
