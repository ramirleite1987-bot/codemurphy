"""review.reuse_unchanged: a file that did not change since the last review of its PR keeps the result."""
from contextlib import chdir, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from codemurphy.cli import main
from codemurphy.config import ConfigError, load_config
from codemurphy.context import reference
from codemurphy.diff import parse_patch
from codemurphy.github import _BODY_LIMIT, GitHubError
from codemurphy.providers import ModelError
from codemurphy.render import markdown
from codemurphy.reuse import PREFIX as LINE
from codemurphy.reuse import Memory
from codemurphy.review import run_review
from codemurphy.telemetry import REVIEW_EVENT, review_events
from examples.benchmark.pushes import replay

from test_batch_size import rows_of
from test_github import BASE, PREFIX, REPO, comparison, pull
from test_notice import PUBLISHER, THREAD, Api, entry
from test_review_stages import added, answer, config, finding

KEY = "sk-fixture-0123456789abcdef"
SMALL = {"chunk_chars": 256}
FIRST, SECOND, THIRD = "1" * 40, "2" * 40, "3" * 40


def memory(cfg=None, *, key=KEY, repo=REPO, number=5, refs=()):
    return Memory(key, repo, number, cfg or config(two=False), refs)


def code(path, lines=5):
    """Lines that are unlike those of other files; SMALL gives each five of them their own request."""
    return parse_patch(path, entry(path, lines)["patch"], lines)


def kept(before, after, clean=None, *, refs=((), ())):
    """What the review of `after` keeps from that of `before`, whose files in `clean` (default all) had nothing to report."""
    line = memory(refs=refs[0]).write(FIRST, before, clean or [file.path for file in before], 1)
    later = memory(refs=refs[1])
    paths, reason = later.keep(after, later.read([line]))
    return sorted(paths), reason


class LineTests(TestCase):
    files = [added("src/a.ts", "secretPlan();"), added("src/b.ts", "b();")]

    def test_only_its_author_can_read_or_write_the_line(self):
        line = memory().write(FIRST, self.files, ["src/a.ts"], 1700000000)
        self.assertRegex(line, r"^<!-- [^<>\n]+ -->$")
        self.assertNotIn("--", line[4:-3])
        for text in ("src/a.ts", "secretPlan", KEY):
            self.assertNotIn(text, line)
        earlier = memory().read(["Approved\n<!-- other -->", f"text\n{line}\nmore"])
        self.assertEqual((earlier.head, sorted(clean for _, clean in earlier.files.values())), (FIRST, [False, True]))

        cfg = config(two=False)
        for other in (memory(key=KEY + "x"), memory(number=6), memory(repo="owner/other"),
                      memory(replace(cfg, min_severity="high")), memory(replace(cfg, instructions="Look closer."))):
            self.assertIsNone(other.read([line]))
        with patch("codemurphy.reuse.__version__", "9.9.9"):
            self.assertIsNone(memory().read([line]))
        # Limits on when to review do not change what a review says.
        self.assertIsNotNone(memory(replace(cfg, max_changed_lines=10, skip_bots=True)).read([line]))

    def test_an_edited_line_counts_for_nothing(self):
        line = memory().write(FIRST, self.files, ["src/a.ts"], 1)
        self.assertIsNotNone(memory().read([line]))
        entries = line.split(":")[3]
        for edited in (line.replace(FIRST, SECOND), line.replace(entries, entries[:-1] + "1"),
                       line.replace(entries, entries[:19]), line.replace(LINE + "1:", LINE + "2:"), "> " + line, line[:-1]):
            with self.subTest(edited=edited):
                self.assertNotEqual(edited, line)
                self.assertIsNone(memory().read([edited]))

    def test_the_newest_line_counts_wherever_it_is(self):
        old, new = memory().write(FIRST, self.files, [], 10), memory().write(SECOND, self.files, [], 20)
        for bodies in ([old, new], [new, old], [f"{new}\n{old}"], [f"{LINE}broken -->", new, ""]):
            self.assertEqual(memory().read(bodies).head, SECOND)
        self.assertIsNone(memory().read([]))

    def test_a_credential_that_could_be_guessed_is_refused(self):
        for key in (None, "", "short-key"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "20 characters"):
                memory(key=key)

    def test_the_option_is_a_boolean(self):
        self.assertFalse(load_config().reuse_unchanged)
        with self.assertRaises(ConfigError):
            load_config({"review": {"reuse_unchanged": "yes"}})


class KeepTests(TestCase):
    cart = added("src/cart.ts", "export function totalPrice(items) {")
    other = added("src/clock.ts", "const tick = 1;")

    def test_only_what_changed_or_had_something_to_report_is_reviewed_again(self):
        changed = added("src/cart.ts", "export function totalPrice(items, tax) {")
        self.assertEqual(kept([self.cart, self.other], [self.cart, self.other]), (["src/cart.ts", "src/clock.ts"], None))
        self.assertEqual(kept([self.cart, self.other], [changed, self.other])[0], ["src/clock.ts"])
        self.assertEqual(kept([self.cart], [self.cart, self.other])[0], ["src/cart.ts"])
        self.assertEqual(kept([self.cart, self.other], [self.cart, self.other], ["src/clock.ts"])[0], ["src/clock.ts"])
        moved = replace(self.cart, previous_path="lib/cart.ts")
        self.assertEqual(kept([self.cart, self.other], [moved, self.other])[0], ["src/clock.ts"])

    def test_a_file_that_uses_a_changed_one_is_reviewed_again(self):
        changed = added("src/cart.ts", "export function totalPrice(items, tax) {")
        for path, line in (("src/cart.test.ts", "it('adds');"), ("src/page.ts", "import { x } from './cart';"),
                           ("src/row.ts", "  show(totalPrice(items));")):
            user = added(path, line)
            with self.subTest(path=path):
                self.assertEqual(kept([self.cart, user, self.other], [changed, user, self.other])[0], ["src/clock.ts"])
                self.assertEqual(len(kept([self.cart, user], [self.cart, user])[0]), 2)

    def test_a_new_body_counts_even_if_its_declaration_did_not_change(self):
        def body(value):
            return parse_patch("src/cart.ts", "@@ -1,3 +1,3 @@\n export function totalPrice(items) {\n-  return 0;\n"
                               f"+  return {value};\n }}", 2)
        user = added("src/row.ts", "  show(totalPrice(items));")
        self.assertEqual(kept([body(1), user, self.other], [body(2), user, self.other])[0], ["src/clock.ts"])

    def test_nothing_is_kept_when_a_file_left_the_change(self):
        self.assertEqual(kept([self.cart, self.other], [self.other]), ([], "a file left the change since the last review"))

    def test_context_that_changed_counts_for_the_files_it_applies_to(self):
        def rules(text):
            return replace(reference("rules", REPO, FIRST, "RULES.md", text.encode()), applies_to=("src/cart.ts",))
        files = [self.cart, self.other]
        self.assertEqual(len(kept(files, files, refs=([rules("Use tabs.")], [rules("Use tabs.")]))[0]), 2)
        self.assertEqual(kept(files, files, refs=([rules("Use tabs.")], [rules("Use spaces.")]))[0], ["src/clock.ts"])

    def test_a_full_review_has_a_reason(self):
        self.assertEqual(memory().keep([self.cart], None), (frozenset(), "there is no earlier result to keep"))
        self.assertIn("each one changed", kept([self.cart], [added("src/cart.ts", "x();")])[1])


class ReviewTests(TestCase):
    a, b, long = code("src/anchor.py"), code("src/border.py"), code("src/corner.py", 10)

    def review(self, files, kept=frozenset(), *, bad=(), late=(), quote="value_0 = 0", broken=(), **options):
        """`bad` files get a finding in their first line, `late` ones only in the second round; `broken` ones no answer."""
        self.sent = []

        def provider(model, system, data, timeout, **_):
            if model.id == "check":
                return answer(confirmed=[])
            rows = json.loads(data)["diff"]
            paths = {row[0] for row in rows}
            self.sent.append(sorted(paths))
            if paths & set(broken):
                raise ModelError("empty", too_much=True)
            wrong = late if "already_reported" in data else bad
            return answer(findings=[finding(row[0], 1, quote) for row in rows if row[0] in wrong and row[2] == 1])
        return run_review(config(**options), files, provider=provider, kept=kept)

    def test_kept_files_are_not_sent_and_still_count_as_covered(self):
        report = self.review([self.a, self.b, self.long], frozenset({"src/corner.py"}))
        coverage = report["coverage"]
        self.assertEqual((self.sent, coverage["partial"]), ([["src/anchor.py", "src/border.py"]], False))
        self.assertEqual(report["clean_files"], ["src/anchor.py", "src/border.py", "src/corner.py"])
        self.assertEqual([coverage[key] for key in ("eligible_lines", "reviewed_lines", "reused_files", "reused_lines",
                                                    "omitted_lines")], [20, 10, 1, 10, 0])
        report = self.review([self.a, self.b], frozenset({"src/anchor.py", "src/border.py"}))
        self.assertEqual((self.sent, report["models"]["main"]["requests"], report["coverage"]["partial"]), ([], 0, False))

    def test_reports_say_nothing_new_without_the_option(self):
        report = self.review([self.a, self.b], None)
        self.assertNotIn("clean_files", report)
        self.assertNotIn("reused_files", report["coverage"])

    def test_a_file_is_clean_only_if_all_of_it_was_read_and_nothing_was_found(self):
        def stats(report, field):
            return report["models"]["main"][field], report["clean_files"]
        a, long = "src/anchor.py", "src/corner.py"
        report = self.review([self.a, self.b, self.long], bad=["src/border.py"], **SMALL)
        self.assertEqual(stats(report, "findings"), (1, [a, long]))
        # The quote is not in the diff, so the answer about that file proves nothing.
        report = self.review([self.a, self.long], bad=[long], quote="somewhere else", **SMALL)
        self.assertEqual(stats(report, "rejected"), (1, [a]))
        # Below the project's own limits there is nothing to report.
        report = self.review([self.a, self.long], bad=[long], min_severity="critical", **SMALL)
        self.assertEqual(stats(report, "filtered"), (1, [a, long]))
        report = self.review([self.a, self.long], broken=[long], **SMALL)
        self.assertEqual(stats(report, "failed_requests"), (2, [a]))
        report = self.review([self.a, self.long], max_batches=2, max_diff_chars=2 * SMALL["chunk_chars"], **SMALL)
        self.assertEqual((report["coverage"]["partial"], report["clean_files"]), (True, [a]))
        report = self.review([self.a, replace(self.b, incomplete=True), replace(self.b, path="x.py", lines=(), missing=True)])
        self.assertEqual(report["clean_files"], [a])

    def test_the_second_round_can_raise_doubts_too(self):
        large = {"large_changes": {"min_lines": 1, "plan": False, "second_round": True}}
        for quote in ("value_0 = 0", "somewhere else"):
            with self.subTest(quote=quote):
                report = self.review([self.a, self.b], late=["src/border.py"], quote=quote, **large, **SMALL)
                self.assertEqual((report["second_round"]["requests"], report["clean_files"]), (2, ["src/anchor.py"]))
        self.assertEqual(self.review([self.a, self.b], **large, **SMALL)["clean_files"], ["src/anchor.py", "src/border.py"])

    def test_the_parts_of_a_batch_count_like_any_answer(self):
        report = self.review([self.a, self.b], broken=["src/border.py"], split_batches=True)
        self.assertEqual((report["models"]["main"]["split_batches"], report["models"]["main"]["failed_requests"]), (1, 1))
        self.assertEqual(report["clean_files"], ["src/anchor.py"])

    def test_blank_lines_need_no_answer(self):
        blank = parse_patch("src/corner.py", "@@ -0,0 +1,20 @@" + "\n+" * 20, 20)
        report = self.review([self.a, blank], anchored_evidence=True, structured_comments=True, **SMALL)
        self.assertLess(len(self.sent), report["coverage"]["batches"])
        self.assertEqual(report["clean_files"], ["src/anchor.py", "src/corner.py"])

    def test_a_credential_in_a_kept_file_is_still_reported(self):
        leak = added("src/keys.ts", "const key = 'ghp_" + "a1B2" * 9 + "';")
        report = self.review([leak, self.b], frozenset({"src/keys.ts"}))
        self.assertEqual([x["path"] for x in report["findings"]], ["src/keys.ts"])

    def test_the_size_of_a_large_change_is_what_is_left_to_review(self):
        large = {"large_changes": {"min_lines": 10, "plan": False, "second_round": True}}
        self.review([self.a, self.b], **large)
        self.assertEqual(len(self.sent), 2)
        self.review([self.a, self.b], frozenset({"src/anchor.py"}), **large)
        self.assertEqual(len(self.sent), 1)


class Pr:
    """A PR on a fake GitHub: each run reads what the earlier ones left there."""

    def __init__(self, *, key=KEY, **review):
        self.key = key
        self.review = {"reuse_unchanged": True, "approval": {"require_verifier": False, "require_addressed": False}, **review}
        if self.review["approval"] is None:
            del self.review["approval"]
        self.reviews, self.comments = [], []

    def run(self, head, files, *, bad=(), broken=(), mode="approve-reject", flags=("--publish",), draft=False):
        """The reviewer finds a defect in the first line of the `bad` files and in any line with a BUG."""
        api = Api({PREFIX: pull(head=head, count=len(files), draft=draft),
                   f"/repos/{REPO}/compare/{BASE}...{head}?per_page=1": comparison(BASE, files),
                   PREFIX + "/files?per_page=100&page=1": files,
                   PREFIX + "/reviews?per_page=100&page=1": list(self.reviews),
                   PREFIX + "/comments?per_page=100&page=1": [], THREAD + "?per_page=100&page=1": list(self.comments)})
        api.notices, sent, sizes = [], [], []
        settings = {"models": [{"id": "m", "provider": "openai-compatible", "model": "x"}], "review": self.review}
        api.blob = lambda *args, **kwargs: json.dumps(settings).encode()

        def provider(model, system, data, timeout, **_):
            rows = list(rows_of(json.loads(data)))
            paths = {path for path, *_ in rows}
            sent.extend(sorted(paths))
            sizes.append(len(system) + len(data))
            if paths & set(broken):
                raise ModelError("HTTP 500")
            return answer(findings=[finding(path, line, text) for path, _, line, text in rows
                                    if path in bad and line == 1 or "BUG" in text])
        out = StringIO()
        with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "t", "OPENAI_API_KEY": self.key}, clear=True), \
             patch("codemurphy.cli.GitHub", return_value=api), redirect_stdout(out), \
             patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(*a, provider=provider, **k)):
            code = main(["github", "--repo", REPO, "--pr", "5", "--use-base-config", "--trusted-base", "main", "--format",
                         "json", "--publisher-login", PUBLISHER, "--review-mode", mode, *flags])
        review = next((body for path, body in api.calls if path == PREFIX + "/reviews"), None)
        if review:
            self.reviews.append({"user": {"login": PUBLISHER}, "commit_id": head, "body": review["body"], "state": {
                "COMMENT": "COMMENTED", "APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}[review["event"]]})
        for _, _, body in api.notices:
            self.comments = [{"id": 7, "user": {"login": PUBLISHER}, "body": body}]
        return SimpleNamespace(code=code, report=json.loads(out.getvalue()), sent=sent, sizes=sizes, review=review,
                               notice=api.notices[-1][2] if api.notices else None)


class GitHubTests(TestCase):
    # Each file is one request with SMALL, and none has to do with another.
    a, b, c = (entry(path, 5) for path in ("src/anchor.py", "src/border.py", "src/corner.py"))

    def fixed(self, item):
        return {**item, "patch": item["patch"].replace("value_0 = 0", "first = 0").replace("value_", "item_")}

    def test_the_next_push_reviews_only_what_changed(self):
        pr = Pr(**SMALL)
        first = pr.run(FIRST, [self.a, self.b], bad=["src/border.py"])
        self.assertEqual((first.code, first.review["event"], len(first.sent)), (0, "REQUEST_CHANGES", 2))
        self.assertEqual(first.review["body"].count(LINE), 1)
        self.assertIn("Every file was reviewed: there is no earlier result to keep.", markdown(first.report))
        second = pr.run(SECOND, [self.a, self.fixed(self.b)])
        self.assertEqual((second.code, second.review["event"], second.sent), (0, "APPROVE", ["src/border.py"]))
        self.assertIn(f"1 file(s) unchanged since the review of commit {FIRST[:12]} (5 changed lines) keep its result",
                      second.review["body"])
        # The result travels from review to review, not only from the first one.
        third = pr.run(THIRD, [self.a, self.fixed(self.b), self.c])
        self.assertEqual((third.review["event"], third.sent), ("APPROVE", ["src/corner.py"]))
        self.assertIn(f"2 file(s) unchanged since the review of commit {SECOND[:12]}", third.review["body"])

    def test_a_file_with_a_finding_is_reviewed_until_it_is_clean(self):
        pr = Pr(**SMALL)
        for head in (FIRST, SECOND):
            result = pr.run(head, [self.a, self.b], bad=["src/border.py"])
            self.assertEqual(result.review["event"], "REQUEST_CHANGES")
        self.assertEqual(result.sent, ["src/border.py"])

    def test_nothing_left_to_review_is_a_complete_review(self):
        pr = Pr(**SMALL, exclude=["docs/**"])
        pr.run(FIRST, [self.a, entry("docs/x.md")])
        result = pr.run(SECOND, [self.a, entry("docs/x.md", 9)])
        self.assertEqual((result.code, result.review["event"], result.sent, result.notice), (0, "APPROVE", [], None))
        [event] = [x["properties"] for x in review_events(result.report, command="github", exit_code=0, duration_ms=1, environ={})
                   if x["event"] == REVIEW_EVENT]
        self.assertEqual((event["reused_files"], event["reused_lines"], event["reviewed_lines"], event["requests"]), (1, 5, 0, 0))

    def test_running_again_goes_on_from_what_was_read(self):
        pr = Pr(**SMALL)
        first = pr.run(FIRST, [self.a, self.b], broken=["src/border.py"])
        self.assertEqual((first.code, first.review), (2, None))
        self.assertIn("1 file(s) already reviewed without findings are kept", first.notice)
        self.assertIn(LINE, first.notice)
        second = pr.run(FIRST, [self.a, self.b])
        self.assertEqual((second.code, second.review["event"], second.sent), (0, "APPROVE", ["src/border.py"]))
        # The review has the line now, and the notice no longer says that something is missing.
        self.assertIn(f"Review completed at commit {FIRST[:12]}", second.notice)
        self.assertNotIn(LINE, second.notice)

    def test_a_change_above_the_batch_limit_is_covered_in_more_than_one_run(self):
        pr = Pr(**SMALL, max_batches=1, max_diff_chars=SMALL["chunk_chars"])
        files = [self.a, self.b, self.c]
        for done in (5, 10):
            result = pr.run(FIRST, files)
            self.assertEqual((result.code, result.review), (2, None))
            self.assertIn(f"Only {done} of 15 changed lines fit in the review.", result.notice)
        result = pr.run(FIRST, files)
        self.assertEqual((result.code, result.review["event"], result.sent), (0, "APPROVE", ["src/corner.py"]))

    def test_a_run_without_the_model_does_not_lose_the_result(self):
        pr = Pr(**SMALL)
        pr.run(FIRST, [self.a, self.b], broken=["src/border.py"])
        pr.review["max_changed_lines"] = 3
        stopped = pr.run(SECOND, [self.a, self.b])
        self.assertIn("above the limit of 3", stopped.notice)
        self.assertIn(LINE, stopped.notice)
        del pr.review["max_changed_lines"]
        self.assertEqual(pr.run(SECOND, [self.a, self.b]).sent, ["src/border.py"])

    def test_a_dismissed_review_still_says_what_was_read(self):
        pr = Pr(**SMALL)
        pr.run(FIRST, [self.a, self.b], bad=["src/border.py"])
        pr.reviews[0]["state"] = "DISMISSED"
        self.assertEqual(pr.run(FIRST, [self.a, self.b]).sent, ["src/border.py"])

    def test_a_line_somebody_else_posts_is_not_read(self):
        pr = Pr(**SMALL)
        pr.run(FIRST, [self.a, self.b])
        pr.reviews[0]["user"]["login"] = "contributor"
        self.assertEqual(len(pr.run(SECOND, [self.a, self.b]).sent), 2)

    def test_comment_mode_keeps_results_too_but_not_for_a_verdict(self):
        pr = Pr(**SMALL)
        pr.run(FIRST, [self.a, self.b], mode="comment", bad=["src/border.py"])
        result = pr.run(SECOND, [self.a, self.b, self.c], mode="comment")
        self.assertEqual((result.review["event"], result.sent), ("COMMENT", ["src/border.py", "src/corner.py"]))
        result = pr.run(THIRD, [self.a, self.b, self.c])
        self.assertEqual((result.review["event"], len(result.sent)), ("APPROVE", 3))

    def test_other_runs_stay_as_they_were(self):
        files = [self.a, self.b]
        for name, options, run in (("off", {"reuse_unchanged": False}, {}), ("report only", {}, {"flags": ()}),
                                   ("incremental", {"approval": None}, {"mode": "comment", "flags": ("--publish", "--incremental")}),
                                   ("compare", {"approval": None}, {"mode": "comment", "flags": ("--publish", "--mode", "compare")})):
            with self.subTest(name=name):
                result = Pr(**{**SMALL, **options}).run(FIRST, files, **run)
                self.assertEqual((result.code, len(result.sent)), (0, 2))
                self.assertNotIn("reuse", result.report)
                self.assertNotIn(LINE, (result.review or {"body": ""})["body"])

    def test_problems_lead_to_a_full_review_that_says_why(self):
        pr = Pr(key="short", **SMALL)
        result = pr.run(FIRST, [self.a, self.b])
        self.assertEqual((result.review["event"], len(result.sent)), ("APPROVE", 2))
        self.assertIn("needs a model credential of 20 characters or more; every file was reviewed", result.report["warnings"][0])
        self.assertNotIn(LINE, result.review["body"])
        pr = Pr(**SMALL)
        pr.run(FIRST, [self.a, self.b])
        for error, text in ((GitHubError("GitHub HTTP 502"), "GitHub HTTP 502"), (KeyError("body"), "unexpected GitHub response")):
            with patch("codemurphy.cli.own_texts", side_effect=error):
                result = pr.run(SECOND, [self.a, self.b])
            self.assertEqual((result.review["event"], len(result.sent)), ("APPROVE", 2))
            self.assertIn(f"Every file was reviewed: the earlier result could not be read: {text}.", markdown(result.report))
            self.assertIn(LINE, result.review["body"])
            pr.reviews.pop()

    def test_a_line_that_does_not_fit_is_left_out(self):
        pr = Pr(**SMALL)
        with patch("codemurphy.reuse.Memory.write", return_value=LINE + "x" * _BODY_LIMIT):
            result = pr.run(FIRST, [self.a])
        self.assertEqual(result.review["event"], "APPROVE")
        self.assertLess(len(result.review["body"]), 2000)


class TogetherTests(TestCase):
    """Everything that sends less to the model, on the same three pushes of a PR."""

    @staticmethod
    def file(path, *lines):
        lines = [f"{line} {path}" for line in lines]
        return {"filename": path, "additions": len(lines), "deletions": 0,
                "patch": f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + line for line in lines)}

    def test_the_same_defects_are_found_with_less_than_half_of_the_text(self):
        def source(name, *bugs, edits=0):
            return self.file(f"src/{name}/{name}.ts", *(f"step({i}); // {'BUG' if i in bugs else 'fine'}" for i in range(30 + edits)))
        quiet = [source(name) for name in ("anchor", "border", "corner", "driver", "engine", "folder")]
        tests = [self.file(f"src/{name}/{name}.test.ts", *(f"check({i});" for i in range(30))) for name in ("anchor", "border")]
        lock = self.file("yarn.lock", *(f"package-{i}" for i in range(60)))
        pushes = ((FIRST, [*quiet, source("garden", 3, 17), source("hammer", 8), *tests, lock]),
                  (SECOND, [*quiet, source("garden", 17), source("hammer", edits=2), *tests, lock]),
                  (THIRD, [*quiet[1:], source("anchor", 30, edits=1), source("garden"), source("hammer", edits=2), *tests, lock]))
        today = Pr(reuse_unchanged=False, chunk_chars=2000, max_batches=32)
        less = Pr(skip_files=["tests", "generated"], compact_diff=True, split_batches=True, chunk_chars=4000)
        calls, text, found = [0, 0], [0, 0], []
        for head, files in pushes:
            runs = [pr.run(head, files) for pr in (today, less)]
            defects, same = ({(x["path"], x["line"]) for x in run.report["findings"]} for run in runs)
            self.assertEqual((defects, runs[0].review["event"]), (same, runs[1].review["event"]))
            found.append(len(defects))
            for i, run in enumerate(runs):
                self.assertFalse(run.report["coverage"]["partial"])
                calls[i] += len(run.sizes)
                text[i] += sum(run.sizes)
        self.assertEqual(found, [3, 1, 1])
        self.assertLess(calls[1], calls[0] / 4)
        self.assertLess(text[1], text[0] / 2)

    def test_the_example_replays_each_push_with_what_the_one_before_left(self):
        def git(*args):
            return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                                  check=True, capture_output=True, text=True).stdout.strip()

        def push(**files):
            for name, count in files.items():
                Path(f"{name}.py").write_text("".join(f"{name}_{i} = {i}\n" for i in range(count)))
            git("add", ".")
            git("commit", "--allow-empty", "-qm", "push")
            return git("rev-parse", "HEAD")
        with TemporaryDirectory() as folder, chdir(folder):
            git("init", "-q")
            base = push()
            pushes = [(base, push(border=5, corner=5)), (base, push(corner=6))]
            today, less = [replay(config(two=False, reuse_unchanged=value), 1, pushes) for value in (False, True)]
        self.assertEqual([(x["pushes"], x["eligible_lines"], x["reviewed_lines"], x["reused_lines"], x["partial"])
                          for x in (today, less)], [(2, 21, 21, 0, 0), (2, 21, 16, 5, 0)])
        self.assertLess(less["input_chars"], today["input_chars"])
