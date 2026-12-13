"""Score-based verdicts (review.approval): score, earlier threads, the re-check and the published decision."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from codemurphy import approval
from codemurphy.cli import main
from codemurphy.config import Approval, ConfigError, load_config
from codemurphy.diff import parse_patch
from codemurphy.github import GitHubError
from codemurphy.providers import ModelError, Reply
from codemurphy.render import verdict_summary
from codemurphy.review import config_fingerprint, run_review
from test_github import BASE, PREFIX, REPO, FakeGitHub, changed, compare_path, comparison, pull

PUBLISHER = "codemurphy[bot]"
POLICY = Approval()


def thread(author="codemurphy", kind="Bot", body="**Bug** <!-- codemurphy-finding:" + "a" * 24 + " -->",
           replies=(), resolved=False, outdated=False, path="x.py", line=1):
    comments = [{"author": {"login": author, "__typename": kind}, "body": body,
                 "url": "https://github.com/owner/demo/pull/5#discussion_r1"}]
    comments += [{"author": {"login": who, "__typename": "User"}, "body": text, "url": ""} for who, text in replies]
    return {"isResolved": resolved, "isOutdated": outdated, "path": path, "line": line, "originalLine": line,
            "comments": {"totalCount": len(comments), "nodes": comments}}


def finding(severity):
    return {"severity": severity}


class ScoreTests(unittest.TestCase):
    def test_score_subtracts_configured_points_and_never_goes_below_zero(self):
        self.assertEqual(approval.score([], POLICY), 100)
        self.assertEqual(approval.score([finding("medium"), finding("low")], POLICY), 88)
        self.assertEqual(approval.score([finding("high")], POLICY), 70)
        self.assertEqual(approval.score([finding("critical"), finding("high")], POLICY), 0)
        custom = load_config({"review": {"approval": {"penalties": {"high": 5}}}}).approval
        self.assertEqual(approval.score([finding("high")], custom), 95)

    def test_decide_requires_score_and_addressed_threads(self):
        done = [{"state": "resolved"}, {"state": "fixed"}, {"state": "answered"}]
        self.assertEqual(approval.decide([finding("medium")], done, POLICY)["event"], "APPROVE")
        self.assertEqual(approval.decide([finding("high")], done, POLICY)["reasons"], ["score"])
        open_row = {"state": "pending", "kind": "human", "path": "x.py", "line": 1, "url": "", "title": "t",
                    "reason": "unresolved reviewer thread"}
        result = approval.decide([], [open_row], POLICY)
        self.assertEqual((result["event"], result["reasons"]), ("REQUEST_CHANGES", ["threads"]))
        self.assertEqual(result["threads"]["pending"][0]["reason"], "unresolved reviewer thread")
        self.assertNotIn("thread", result["threads"]["pending"][0])
        self.assertEqual(approval.decide([], [], POLICY, threads_checked=False)["reasons"], ["threads_unavailable"])
        relaxed = Approval(require_addressed=False)
        self.assertEqual(approval.decide([], [open_row], relaxed)["event"], "APPROVE")
        self.assertEqual(approval.decide([], [], Approval(min_score=100))["event"], "APPROVE")


class ConfigTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        self.assertIsNone(load_config().approval)
        policy = load_config({"review": {"approval": {}}}).approval
        self.assertEqual((policy.min_score, policy.penalty("medium"), policy.require_verifier), (80, 10, True))
        for bad in ({"min_score": 101}, {"min_score": "80"}, {"penalties": {"severe": 1}},
                    {"penalties": {"high": -1}}, {"check_threads": "yes"}, {"unknown": 1}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                load_config({"review": {"approval": bad}})

    def test_approval_policy_does_not_change_the_review_fingerprint(self):
        self.assertEqual(config_fingerprint(load_config()),
                         config_fingerprint(load_config({"review": {"approval": {"min_score": 60}}})))


class ClassifyTests(unittest.TestCase):
    def classify(self, threads, current=(), policy=POLICY):
        return approval.classify(threads, publisher=PUBLISHER, pr_author="contributor", current=set(current),
                                 policy=policy)

    def test_states(self):
        rows = self.classify([
            thread(resolved=True),
            thread(),                                   # same line, not reported again: needs a check
            thread(outdated=True),                      # line changed and not reported again: fixed
            thread(author="alice", kind="User", body="Please rename"),
            thread(author="contributor", kind="User", body="Note to self"),  # the PR author's own note
            thread(author="dependabot", kind="Bot", body="bump"),            # another bot
            thread(body="Agent evals: PASS"),          # same account, but not a CodeMurphy finding
        ])
        self.assertEqual([r["state"] for r in rows], ["resolved", "check", "fixed", "pending"])
        self.assertEqual(rows[3]["kind"], "human")

    def test_finding_reported_again_stays_pending_even_when_outdated(self):
        [row] = self.classify([thread(outdated=True)], current={"a" * 24})
        self.assertEqual((row["state"], row["reason"]), ("pending", "still reported by this review"))

    def test_human_threads_can_be_left_out(self):
        rows = self.classify([thread(author="alice", kind="User")], policy=Approval(human_threads=False))
        self.assertEqual(rows, [])

    def test_publisher_login_matches_with_or_without_bot_suffix(self):
        self.assertEqual(approval.bare_login("CodeMurphy[bot]"), "codemurphy")
        [row] = approval.classify([thread(resolved=True)], publisher="codemurphy", pr_author="x",
                                  current=set(), policy=POLICY)
        self.assertEqual(row["kind"], "codemurphy")

    def test_title_hides_markers(self):
        [row] = self.classify([thread(body="### Null crash\n<!-- codemurphy-finding:" + "b" * 24 + " -->")])
        self.assertEqual(row["title"], "Null crash")


class JudgeTests(unittest.TestCase):
    files = (parse_patch("x.py", "@@ -1 +1,2 @@\n-a = 1\n+a = 2\n+b = 3", 3),)
    model = load_config({"models": [{"id": "m", "provider": "openai-compatible", "model": "x"}]}).models[0]
    config = load_config()

    def rows(self, count=2):
        threads = [thread(replies=[("contributor", "Fixed: `a` is validated by the caller (see api.py:10)")])
                   for _ in range(count)]
        return approval.classify(threads, publisher=PUBLISHER, pr_author="contributor", current=set(), policy=POLICY)

    def test_model_answers_decide_each_thread(self):
        rows = self.rows()
        seen = {}

        def provider(model, system, data, timeout):
            seen["data"] = json.loads(data)
            seen["system"] = system
            return Reply(json.dumps({"threads": [{"id": "T1", "addressed": True, "reason": "Caller validates."},
                                                 {"id": "T2", "addressed": False, "reason": "Only a promise."}]}), 1, 1)

        self.assertEqual(approval.judge(rows, self.files, self.model, self.config, provider), [])
        self.assertEqual([r["state"] for r in rows], ["answered", "pending"])
        self.assertEqual(rows[1]["reason"], "Only a promise.")
        first = seen["data"]["threads"][0]
        self.assertEqual([c["from"] for c in first["comments"]], ["codemurphy", "reply"])
        self.assertNotIn("codemurphy-finding", first["comments"][0]["text"])
        self.assertEqual(first["current_code"], [[1, "a = 2"], [2, "b = 3"]])
        self.assertIn("untrusted", seen["system"])

    def test_failures_and_missing_answers_never_count_as_addressed(self):
        for reply in ("not json", json.dumps({"threads": [{"id": "T1", "addressed": "yes"}]}),
                      json.dumps({"threads": [{"id": "T9", "addressed": True}]})):
            with self.subTest(reply=reply):
                rows = self.rows(1)
                approval.judge(rows, self.files, self.model, self.config, lambda *a: Reply(reply, 1, 1))
                self.assertEqual(rows[0]["state"], "pending")

        def broken(*args):
            raise ModelError("HTTP 500")
        rows = self.rows(1)
        warnings = approval.judge(rows, self.files, self.model, self.config, broken)
        self.assertEqual((rows[0]["state"], rows[0]["reason"]), ("pending", "re-check failed"))
        self.assertIn("HTTP 500", warnings[0])

    def test_thread_cap(self):
        rows = self.rows(approval.MAX_JUDGED_THREADS + 2)
        answers = [{"id": f"T{i}", "addressed": True, "reason": ""} for i in range(1, 30)]
        warnings = approval.judge(rows, self.files, self.model, self.config,
                                  lambda *a: Reply(json.dumps({"threads": answers}), 1, 1))
        self.assertEqual(sum(r["state"] == "answered" for r in rows), approval.MAX_JUDGED_THREADS)
        self.assertEqual(sum(r["state"] == "pending" for r in rows), 2)
        self.assertTrue(warnings)


class ThreadApi(FakeGitHub):
    def __init__(self, responses, pages=None, fail=False):
        super().__init__(responses)
        self.pages = list(pages or [[]])
        self.fail = fail

    def graphql(self, query, variables):
        self.calls.append(("/graphql", variables))
        if self.fail:
            raise GitHubError("GitHub GraphQL request failed")
        nodes = self.pages.pop(0)
        more = bool(self.pages)
        return {"repository": {"pullRequest": {"reviewThreads": {
            "nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": "c1" if more else None}}}}}


class FetchTests(unittest.TestCase):
    def test_pages_until_done(self):
        api = ThreadApi({}, pages=[[thread()], [thread(resolved=True)]])
        self.assertEqual(len(approval.fetch_threads(api, REPO, 5)), 2)
        cursors = [body["cursor"] for path, body in api.calls if path == "/graphql"]
        self.assertEqual(cursors, [None, "c1"])

    def test_graphql_errors_raise(self):
        api = FakeGitHub({})
        api.request = lambda path, body=None: {"errors": [{"message": "x"}], "data": None}
        with self.assertRaises(GitHubError):
            api.graphql("query", {})


SINGLE = {
    "primary": "reviewer",
    "models": [{"id": "reviewer", "provider": "openai-compatible", "model": "gpt-5-mini",
                "api_key_env": "OPENAI_API_KEY"}],
    "review": {"language": "Português do Brasil", "structured_comments": True, "anchored_evidence": True,
               "approval": {"min_score": 80, "require_verifier": False}},
}


def proposal(severity):
    return {"anchor_id": "D1", "severity": severity, "category": "correctness", "confidence": .95,
            "title": "Modo de teste ativo", "trigger": "Ao iniciar.", "impact": "O modo fica ativo.",
            "before_behavior": "O ambiente controlava.", "suggestion": "Leia a configuração.",
            "verification": "Teste."}


class EndToEndTests(unittest.TestCase):
    def run_cli(self, severity=None, threads=(), fail=False, judge=None, extra=(), config=SINGLE):
        api = ThreadApi({PREFIX: pull(), compare_path(BASE): comparison(BASE, [changed()]),
                         PREFIX + "/files?per_page=100&page=1": [changed()],
                         PREFIX + "/reviews?per_page=100&page=1": []}, pages=[list(threads)], fail=fail)
        api.blob = lambda *args, **kwargs: json.dumps(config).encode()

        def provider(model, system, data, timeout):
            return Reply(json.dumps({"findings": [proposal(severity)] if severity else []}), 10, 4)

        def run(*args, **kwargs):
            return run_review(*args, provider=provider, **kwargs)

        out = StringIO()
        judge = judge or (lambda *a, **k: Reply(json.dumps({"threads": []}), 1, 1))
        with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture", "OPENAI_API_KEY": "fixture"}, clear=True), \
             patch("codemurphy.cli.GitHub", return_value=api), patch("codemurphy.approval.call", side_effect=judge), \
             patch("codemurphy.cli.run_review", side_effect=run), redirect_stdout(out):
            code = main(["github", "--repo", REPO, "--pr", "5", "--use-base-config", "--trusted-base", "main",
                         "--publisher-login", PUBLISHER, "--format", "json", *extra])
        posted = [b for p, b in api.calls if p == PREFIX + "/reviews"]
        return code, json.loads(out.getvalue()), posted

    def publish(self, **kwargs):
        return self.run_cli(extra=("--publish", "--review-mode", "approve-reject"), **kwargs)

    def test_medium_finding_above_the_bar_approves_with_the_comment_inline(self):
        code, report, [review] = self.publish(severity="medium")
        self.assertEqual((code, review["event"]), (0, "APPROVE"))
        self.assertEqual(report["approval"]["score"], 90)
        self.assertEqual(len(review["comments"]), 1)
        self.assertIn("**Score:** 90/100 (mínimo 80)", review["body"])
        self.assertIn("CodeMurphy · Aprovado", review["body"])

    def test_high_finding_below_the_bar_requests_changes(self):
        code, report, [review] = self.publish(severity="high")
        self.assertEqual((review["event"], report["approval"]["reasons"]), ("REQUEST_CHANGES", ["score"]))
        self.assertEqual(len(review["comments"]), 1)

    def test_open_reviewer_thread_requests_changes_without_new_findings(self):
        code, report, [review] = self.publish(threads=[thread(author="alice", kind="User", body="Rename this")])
        self.assertEqual((review["event"], review["comments"]), ("REQUEST_CHANGES", []))
        self.assertIn("Rename this", review["body"])
        self.assertIn("comentários anteriores pendentes", review["body"])

    def test_answered_codemurphy_thread_is_rechecked_and_approved(self):
        answered = thread(replies=[("contributor", "The caller validates `a` first (api.py:10).")])
        judge = lambda *a, **k: Reply(json.dumps({"threads": [{"id": "T1", "addressed": True, "reason": "ok"}]}), 1, 1)
        code, report, [review] = self.publish(threads=[answered], judge=judge)
        self.assertEqual(review["event"], "APPROVE")
        self.assertEqual(report["approval"]["threads"]["states"], {"answered": 1})

    def test_unreadable_threads_withhold_the_verdict(self):
        code, report, posted = self.publish(fail=True)
        self.assertEqual((code, posted), (2, []))
        self.assertIn("could not be read", report["publication"])

    def test_files_excluded_by_policy_do_not_block_a_scored_verdict(self):
        policy = json.loads(json.dumps(SINGLE))
        policy["review"]["exclude"] = ["docs/**"]
        api_files = [changed(), changed("docs/readme.md")]
        api = ThreadApi({PREFIX: pull(count=2), compare_path(BASE): comparison(BASE, api_files),
                         PREFIX + "/reviews?per_page=100&page=1": []})
        api.blob = lambda *args, **kwargs: json.dumps(policy).encode()
        out = StringIO()
        with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture", "OPENAI_API_KEY": "fixture"}, clear=True), \
             patch("codemurphy.cli.GitHub", return_value=api), \
             patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(
                 *a, provider=lambda *x: Reply('{"findings": []}', 1, 1), **k)), redirect_stdout(out):
            code = main(["github", "--repo", REPO, "--pr", "5", "--use-base-config", "--trusted-base", "main",
                         "--publisher-login", PUBLISHER, "--format", "json", "--publish", "--review-mode",
                         "approve-reject"])
        report = json.loads(out.getvalue())
        self.assertEqual(report["coverage"]["excluded_files"], 1)
        [review] = [b for p, b in api.calls if p == PREFIX + "/reviews"]
        self.assertEqual((code, review["event"]), (0, "APPROVE"))
        # Without review.approval the legacy rule still withholds (test_github covers it).

    def test_verifier_stays_required_unless_turned_off(self):
        strict = json.loads(json.dumps(SINGLE))
        strict["review"]["approval"]["require_verifier"] = True
        code, report, posted = self.publish(config=strict)
        self.assertEqual((code, posted), (2, []))
        self.assertIn("second reviewer", report["publication"])

    def test_report_only_run_shows_the_would_be_verdict(self):
        code, report, posted = self.run_cli(severity="high")
        self.assertEqual(posted, [])
        self.assertEqual(report["approval"]["event"], "REQUEST_CHANGES")
        out = StringIO()
        api = ThreadApi({PREFIX: pull(), PREFIX + "/files?per_page=100&page=1": [changed()]})
        api.blob = lambda *args, **kwargs: json.dumps(SINGLE).encode()
        with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture", "OPENAI_API_KEY": "fixture"}, clear=True), \
             patch("codemurphy.cli.GitHub", return_value=api), \
             patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(
                 *a, provider=lambda *x: Reply('{"findings": []}', 1, 1), **k)), redirect_stdout(out):
            main(["github", "--repo", REPO, "--pr", "5", "--use-base-config", "--trusted-base", "main",
                  "--format", "markdown"])
        self.assertIn("Score-based verdict: **approve**", out.getvalue())


class RenderTests(unittest.TestCase):
    def test_summary_lists_pending_threads_without_active_markup(self):
        decision = approval.decide([], [{"state": "pending", "kind": "human", "path": "a.py", "line": 3,
                                         "url": "javascript:alert(1)", "title": "@team <b>x</b>",
                                         "reason": "unresolved reviewer thread"}], POLICY)
        text = verdict_summary({"language": "English", "approval": decision}, 0, 0)
        self.assertIn("Changes requested", text)
        self.assertNotIn("javascript:", text)
        self.assertNotIn("<b>", text)
        self.assertNotIn("@team", text)


if __name__ == "__main__":
    unittest.main()
