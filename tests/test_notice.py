"""The PR comment that says a commit got no review, so a green job is not read as an approval."""
from contextlib import redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

from codemurphy.cli import main
from codemurphy.github import GitHubError
from codemurphy.providers import ModelError, Reply
from codemurphy.render import UNCONFIRMED, markdown, notice, notice_reasons
from codemurphy.review import run_review
from test_github import BASE, HEAD, PREFIX, REPO, FakeGitHub, compare_path, comparison, pull, review_provider

PUBLISHER = "codemurphy-review[bot]"
THREAD = f"/repos/{REPO}/issues/5/comments"
MARK = "<!-- codemurphy-notice -->"
CLEAN = Reply('{"findings": []}', 1, 1)
SECOND = {"models": [{"id": "main", "model": "reviewer"}, {"id": "check", "model": "verifier"}],
          "verify_with": "check", "approval": {"require_addressed": False}}


def entry(path="x.py", lines=1):
    return {"filename": path, "additions": lines, "deletions": 0,
            "patch": f"@@ -0,0 +1,{lines} @@\n" + "".join(f"+value_{i} = {i}\n" for i in range(lines))}


TEST_MODE = {"filename": "x.py", "additions": 1, "deletions": 0, "patch": "@@ -0,0 +1 @@\n+test = True"}


def comment(body, login=PUBLISHER, number=7):
    return {"id": number, "user": {"login": login}, "body": body}


class Api(FakeGitHub):
    """Records the HTTP method of each write; `refuse` makes conversation writes fail."""
    refuse = False

    def request(self, path, body=None, *, method=None):
        if body is not None and "/issues/" in path:
            self.notices.append((method or "POST", path, body["body"]))
            if self.refuse:
                raise GitHubError("GitHub HTTP 403", 403)
        return super().request(path, body, method=method)


class NoticeTests(TestCase):
    def run_cli(self, *, lines=1, files=None, conversation=(), reviews=(), draft=False, refuse=False, reply=CLEAN,
                flags=("--publish",), models=({"id": "m", "provider": "openai-compatible", "model": "x"},),
                context=None, **review):
        files = files or [entry(lines=lines)]
        api = Api({PREFIX: pull(count=len(files), draft=draft), compare_path(BASE): comparison(BASE, files),
                   PREFIX + "/reviews?per_page=100&page=1": list(reviews),
                   THREAD + "?per_page=100&page=1": list(conversation)})
        api.notices, api.refuse = [], refuse
        config = {"models": list(models), "context": context or {},
                  "review": {"language": "Português do Brasil",
                             "approval": {"require_verifier": False, "require_addressed": False}, **review}}
        api.blob = lambda *args, **kwargs: json.dumps(config).encode()

        def provider(*args):
            if isinstance(reply, Exception):
                raise reply
            return reply(*args) if callable(reply) else reply
        env = {"CODEMURPHY_GITHUB_TOKEN": "fixture", "OPENAI_API_KEY": "fixture",
               "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": REPO, "GITHUB_RUN_ID": "42"}
        out = StringIO()
        with patch.dict("os.environ", env, clear=True), patch("codemurphy.cli.GitHub", return_value=api), \
             patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(*a, provider=provider, **k)), \
             redirect_stdout(out):
            code = main(["github", "--repo", REPO, "--pr", "5", "--use-base-config", "--trusted-base", "main",
                         "--publisher-login", PUBLISHER, "--review-mode", "approve-reject", "--format", "json", *flags])
        reviews = [body for path, body in api.calls if path == PREFIX + "/reviews"]
        return code, json.loads(out.getvalue()), reviews, api.notices

    def test_line_limit_is_explained_on_the_pr(self):
        code, _, reviews, notices = self.run_cli(lines=40, max_changed_lines=25)
        self.assertEqual((code, reviews), (2, []))
        [(method, path, body)] = notices
        self.assertEqual((method, path), ("POST", THREAD))
        self.assertIn("Revisão não concluída", body)
        self.assertIn("Isto não é uma aprovação", body)
        self.assertIn("40 linhas nos arquivos revisáveis, acima do limite de 25", body)
        self.assertIn(f"https://github.com/{REPO}/actions/runs/42", body)
        self.assertIn(HEAD[:12], body)

    def test_partial_diff_says_how_much_was_covered(self):
        code, report, reviews, [(_, _, body)] = self.run_cli(
            lines=60, chunk_chars=300, max_diff_chars=600, max_batches=2)
        self.assertEqual((code, reviews), (2, []))
        self.assertIn(f"Só {report['coverage']['reviewed_lines']} de 60 linhas", body)

    def test_a_pr_outside_the_include_rules_names_the_rules(self):
        code, report, reviews, [(_, _, body)] = self.run_cli(include=["apps/**"])
        self.assertEqual((code, reviews, report["models"]["m"]["requests"]), (2, [], 0))
        self.assertIn("Nenhum dos 1 arquivo(s) deste PR entra na revisão", body)
        self.assertIn("`review.include`", body)
        self.assertNotIn("batches", body)
        self.assertIn("leave out every changed file", markdown(report))

    def test_model_failure_is_explained_without_provider_text(self):
        code, _, reviews, [(_, _, body)] = self.run_cli(reply=ModelError("provider detail"))
        self.assertEqual((code, reviews), (2, []))
        self.assertIn("1 de 1 chamadas ao modelo falharam", body)
        self.assertNotIn("provider detail", body)

    def test_a_serious_finding_nobody_confirmed_is_shown_with_its_line(self):
        code, report, reviews, [(_, _, body)] = self.run_cli(
            files=[TEST_MODE], reply=review_provider(1, confirm=False, severity="critical", confidence=.5), **SECOND)
        self.assertEqual((code, reviews, len(report["verification"]["unresolved_ids"])), (2, [], 1))
        self.assertIn("- 1 achado(s) grave(s) sem confirmação do segundo revisor. Podem estar errados", body)
        self.assertIn(f"  - [x\\.py:1](https://github.com/{REPO}/blob/{HEAD}/x.py#L1) · "
                      "**This update always enables test mode** (critical · correctness). "
                      "The flag enables test mode for production requests\\.", body)
        self.assertNotIn("Unconfirmed serious", body)

    def test_a_failed_verification_is_not_told_as_a_finding_nobody_confirmed(self):
        code, report, reviews, [(_, _, body)] = self.run_cli(
            files=[TEST_MODE], reply=review_provider(1, failure="check"), **SECOND)
        self.assertEqual((code, reviews, len(report["verification"]["unresolved_ids"])), (2, [], 1))
        self.assertIn("- 1 de 1 chamadas ao segundo revisor falharam.\n", body)
        self.assertNotIn("grave", body)

    def test_a_confirmed_finding_is_a_review_and_not_a_notice(self):
        code, _, [review], notices = self.run_cli(files=[TEST_MODE], reply=review_provider(1), **SECOND)
        self.assertEqual((code, review["event"], notices), (0, "REQUEST_CHANGES", []))

    def test_later_pushes_edit_the_same_comment(self):
        others = [comment(MARK, login="someone", number=1), comment("unrelated", number=2)]
        _, _, _, notices = self.run_cli(lines=40, max_changed_lines=25,
                                        conversation=[*others, comment("old\n" + MARK)])
        self.assertEqual([(m, p) for m, p, _ in notices], [("PATCH", f"/repos/{REPO}/issues/comments/7")])

    def test_a_published_review_closes_the_notice_and_otherwise_adds_nothing(self):
        code, _, [review], [(method, _, body)] = self.run_cli(conversation=[comment("old\n" + MARK)])
        self.assertEqual((code, review["event"], method), (0, "APPROVE", "PATCH"))
        self.assertIn("Revisão concluída", body)
        _, _, [_], notices = self.run_cli()
        self.assertEqual(notices, [])

    def test_a_refused_notice_never_changes_the_result(self):
        code, report, _, _ = self.run_cli(lines=40, max_changed_lines=25, refuse=True)
        self.assertEqual(code, 2)
        self.assertTrue(any("notice on the PR" in w for w in report["warnings"]))
        code, _, [review], _ = self.run_cli(conversation=[comment("old\n" + MARK)], refuse=True)
        self.assertEqual((code, review["event"]), (0, "APPROVE"))

    def test_a_repeated_run_does_not_contradict_the_review_of_the_same_commit(self):
        earlier = {"user": {"login": PUBLISHER}, "state": "APPROVED", "commit_id": HEAD,
                   "body": f"ok\n<!-- codemurphy:{BASE}:{HEAD} -->"}
        self.assertEqual(self.run_cli(lines=40, max_changed_lines=25, reviews=[earlier])[3], [])

    def test_drafts_and_report_only_runs_stay_quiet(self):
        self.assertEqual(self.run_cli(draft=True)[3], [])
        self.assertEqual(self.run_cli(lines=40, max_changed_lines=25, flags=())[3], [])


class NoticeTextTests(TestCase):
    def test_the_publisher_reason_is_the_fallback_only(self):
        self.assertEqual(notice_reasons({}, fallback="No batches"), ["No batches"])
        report = {"primary": "m", "models": {"m": {"requests": 2, "failed_requests": 0, "rejected": 1}}}
        self.assertEqual(notice_reasons(report, fallback="x"), ["1 model finding(s) had no valid evidence in the diff."])

    def test_path_rules_are_blamed_only_when_they_left_out_every_file(self):
        report = {"mode": "primary", "coverage": {"files": 2, "excluded_files": 2}}
        self.assertIn("None of the 2 file(s)", notice_reasons(report, fallback="x")[0])
        for change in ({"excluded_files": 1}, {"files": 0, "excluded_files": 0}):
            self.assertEqual(notice_reasons({**report, "coverage": {**report["coverage"], **change}}, fallback="x"), ["x"])

    def waiting(self, *issues):
        issues = [{"id": str(i), "path": "a.ts", "side": "RIGHT", "line": i + 1, "severity": "high", "category": "security",
                   "title": "Title", "detail": "Detail.", **issue} for i, issue in enumerate(issues)]
        report = {"primary": "m", "candidates": {"m": [*issues, {**issues[0], "id": "minor"}]},
                  "source": {"kind": "github", "repo": REPO, "head": HEAD},
                  "verification": {"unresolved_ids": [issue["id"] for issue in issues]}}
        return notice_reasons(report, fallback=UNCONFIRMED)

    def test_model_text_and_paths_cannot_change_the_notice(self):
        [reason] = self.waiting({"path": "a b/(c)#1.ts", "title": "@team [x](https://evil.example)\n- done", "detail": "<!-- a"})
        self.assertIn("/a%20b/%28c%29%231.ts#L1)", reason)
        self.assertEqual(reason.count("\n"), 1)
        for text in ("@team", "](https://evil", "<!--"):
            self.assertNotIn(text, reason)

    def test_a_removed_line_has_no_link_in_the_new_code(self):
        [reason] = self.waiting({"side": "LEFT", "line": 7})
        self.assertIn("\n  - a\\.ts:7 (LEFT) · **Title**", reason)
        self.assertNotIn("](", reason)

    def test_many_findings_are_cut_and_the_rest_is_counted(self):
        self.assertEqual(self.waiting(*[{}] * 5)[0].count("**Title**"), 5)
        [reason] = self.waiting(*[{}] * 7)
        self.assertTrue(reason.startswith("7 serious finding(s)"), reason)
        self.assertEqual(reason.count("**Title**"), 5)
        self.assertTrue(reason.endswith("\n  - 2 more in the summary of the run."), reason)

    def test_unposted_findings_are_counted(self):
        text = notice(HEAD, ["r"], findings=2)
        self.assertIn("2 finding(s) from this run were not posted", text)
        self.assertNotIn("See the run", text)
