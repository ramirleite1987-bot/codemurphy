"""What the models are told about files of the change that they do not see, and what happens to claims about them."""
from functools import partial
import json
from unittest import TestCase

from codemurphy.context import Reference
from codemurphy.diff import Patch, parse_patch
from codemurphy.explore import SUBMIT, Repository
from codemurphy.providers import Reply
from codemurphy.render import markdown
from codemurphy.review import run_review

import test_notice
from test_explore import Project, use
from test_notice import entry
from test_review_stages import added, answer, config, finding

TEST = "web/limits.test.ts"
NOTE = f"# {TEST} checks this value."
LIMIT = "max_items: 50"
CLAIM = {"path": "app.yml", "line": 2, "quote": LIMIT, "category": "tests",
         "title": "The new limit fails its test",
         "detail": f"Run `{TEST}` after this change; it still expects 20. The test fails and blocks CI."}


def policy_of(system):
    return json.JSONDecoder().raw_decode(system.rsplit("Trusted project policy:\n", 1)[1])[0]


class Reviews(TestCase):
    workflow = added("app.yml", NOTE, LIMIT)
    test = added(TEST, "expect(limit).toBe(50);")

    def review(self, files=None, findings=(), *, repository=None, refs=(), kept=None, formal=False, context=None, **options):
        """One review: `sent` has (model, policy, input) of each request."""
        self.sent = []

        def provider(model, system, data, timeout, **_):
            exploring = isinstance(data, list)
            reply = partial(use, SUBMIT) if exploring else answer
            data = json.loads(data[0]["content"] if exploring else data)
            self.sent.append((model.id, policy_of(system), data.get("input", data)))
            if "candidates" in data:
                return reply(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in data["candidates"]])
            return reply(findings=[x for x in findings if any(row[0] == x["path"] for row in data["diff"])])
        options = {"exclude": ["**/*.test.ts"], **options}
        return run_review(config(context=context, **options), files or [self.workflow, self.test], refs, provider=provider,
                          repository=repository, kept=kept, formal=formal)

    def also(self):
        return [data.get("also_changed") for _, _, data in self.sent]


class UnseenTestsTests(Reviews):
    def test_the_models_know_that_the_change_has_tests_whatever_rule_leaves_them_out(self):
        for options in ({}, {"exclude": [], "include": ["*.yml"]}, {"exclude": [], "skip_files": ["tests"]},
                        {"exclude": [], "kept": {TEST}}):
            with self.subTest(options=options):
                self.review(findings=[finding("app.yml", 2, LIMIT)], **options)
                self.assertEqual([model for model, _, _ in self.sent], ["main", "check"])
                for _, policy, data in self.sent:
                    self.assertIn("also edits test files that are not in the diff", policy["skipped_tests"])
                    self.assertNotIn("tests", policy["rubric"])
                    self.assertEqual({row[0] for row in data["diff"]}, {"app.yml"})

    def test_nothing_is_said_when_the_models_see_every_test(self):
        source = added("src/a.ts", "run();")
        for files, options in (([source], {}), ([source, added("docs/a.md", "x")], {"include": ["src/**"]}),
                               ([source, self.test], {"exclude": []})):
            with self.subTest(files=[x.path for x in files]):
                self.review(files, **options)
                [(_, policy, data)] = self.sent
                self.assertNotIn("skipped_tests", policy)
                self.assertIn("tests", policy["rubric"])
                self.assertNotIn("also_changed", data)

    def test_a_visible_test_can_still_be_criticized(self):
        weak = finding("tests/b.rs", 1, "assert!(true);", category="tests", title="The test proves nothing")
        report = self.review([added("tests/b.rs", "assert!(true);"), self.test], [weak])
        self.assertIn("tests", self.sent[0][1]["rubric"])
        self.assertIn("unless the test file is in the diff", self.sent[0][1]["skipped_tests"])
        self.assertEqual([x["title"] for x in report["findings"]], ["The test proves nothing"])

    def test_a_claim_about_a_test_nobody_saw_is_dropped_before_the_second_reviewer(self):
        for changes in ({}, {"detail": "The assertion in limits.test.ts still has the old value. CI fails."},
                        {"title": f"{TEST}: outdated limit", "detail": "CI fails."}):
            with self.subTest(changes=changes):
                report = self.review(findings=[finding(**{**CLAIM, **changes})], formal=True, kept=set())
                self.assertEqual(([x[0] for x in self.sent], report["findings"]), (["main"], []))
                self.assertEqual((report["models"]["main"]["filtered"], report["models"]["main"]["rejected"]), (1, 0))
                self.assertEqual(report["verification"]["unresolved_ids"], [])
                self.assertIn("1 filtered by policy", markdown(report))
                self.assertIn("app.yml", report["clean_files"])

    def test_other_findings_stay(self):
        for changes in ({"title": "No test covers the new limit", "detail": "A list of 51 items is not tried."},
                        {"detail": "The page is cut.", "suggestion": f"Raise it and check it in {TEST}."},
                        {"detail": f"See other/{TEST} and {TEST}.snap and {TEST}x."}):
            with self.subTest(changes=changes):
                self.assertEqual(len(self.review(findings=[finding(**{**CLAIM, **changes})])["findings"]), 1)
        # The same claim about a test that the models did see is theirs to make.
        self.assertEqual(len(self.review(findings=[finding(**CLAIM)], exclude=[])["findings"]), 1)

    def test_the_name_of_a_file_cannot_hide_another_kind_of_defect(self):
        # The author of a change picks the names of its files.
        leak = added("a.ts", "send(secret, host);")
        claim = finding("a.ts", 1, "send(secret, host);", detail="The secret goes to evil.test.io.")
        for category in ("security", "correctness"):
            with self.subTest(category=category):
                report = self.review([leak, added("evil.test.io", "x")], [{**claim, "category": category}], include=["*.ts"])
                self.assertEqual(len(report["findings"]), 1)

    def test_a_changed_line_that_names_the_test_can_be_wrong_by_itself(self):
        line = f"exclude: ['{TEST}'],"
        claim = finding("vitest.config.mts", 1, line, category="tests", title="A test no longer runs",
                        detail=f"No job runs {TEST}.")
        report = self.review([added("vitest.config.mts", line), self.test], [claim])
        self.assertEqual([x["title"] for x in report["findings"]], ["A test no longer runs"])

    def test_a_shared_file_name_is_not_enough(self):
        files = [self.workflow, *(added(path, "x") for path in ("a/index.test.ts", "b/index.test.ts", "app/mail/test/route.ts"))]
        for detail, count in (("index.test.ts fails.", 1), ("a/index.test.ts fails.", 0), ("route.ts fails.", 1),
                              ("app/mail/test/route.ts fails.", 0)):
            with self.subTest(detail=detail):
                report = self.review(files, [finding(**{**CLAIM, "detail": detail})], exclude=["a/**", "app/**"])
                self.assertEqual(len(report["findings"]), count)


class AlsoChangedTests(Reviews):
    def names(self, text, *paths):
        """What a request with this line says about other files that change too."""
        self.review([added("app.yml", text), *(Patch(path, (), 1, False, True) for path in paths)], include=["app.yml"])
        [listed] = self.also()
        self.assertEqual("also_changed" in self.sent[0][1], listed is not None)
        return listed

    def test_both_models_learn_that_a_file_the_diff_names_changed_too(self):
        report = self.review(findings=[finding("app.yml", 2, LIMIT)])
        self.assertEqual(self.also(), [[TEST], [TEST]])
        for _, policy, _ in self.sent:
            self.assertIn("also_changed lists files", policy["also_changed"])
        self.assertEqual(report["context_trace"][0]["also_changed"], [TEST])

    def test_only_names_the_request_already_has_are_sent(self):
        self.assertIsNone(self.names("run: build", "docs/plan.md", TEST))
        self.assertEqual(self.names("see docs/plan.md", "docs/plan.md", "docs/secret-client.md"), ["docs/plan.md"])
        self.assertNotIn("secret-client", json.dumps([x[1:] for x in self.sent]))

    def test_a_name_is_a_whole_path(self):
        for text in ("docs/a.md", "`docs/a.md`:", "see ./docs/a.md.", "(docs/a.md)", "docs/a.md:12", "\tdocs/a.md",
                     '"docs/a.md"'):
            with self.subTest(text=text):
                self.assertEqual(self.names(text, "docs/a.md"), ["docs/a.md"])
        for text in ("a.md", "old/docs/a.md", "docs/a.md.bak", "docs/a.mdx", "my-docs/a.md", "docs/a.md/b"):
            with self.subTest(text=text):
                self.assertIsNone(self.names(text, "docs/a.md"))
        self.assertEqual(self.names("app/(shop)/[id]/page.tsx", "app/(shop)/[id]/page.tsx"), ["app/(shop)/[id]/page.tsx"])

    def test_instructions_rules_and_context_count_as_the_request(self):
        guide = Reference("project:1", "acme/shop", "a" * 40, "AGENTS.md", "Keep the docs true:\ndocs/guide.md is one.")
        files = [added("app.yml", "x"), *(Patch(path, (), 1, False, True) for path in ("docs/guide.md", "AGENTS.md"))]
        for options, listed in (({"instructions": "Keep the docs true.\ndocs/guide.md is one."}, files[1:2]),
                                ({"rules": [{"paths": ["*.yml"], "instructions": "Update docs/guide.md."}]}, files[1:2]),
                                ({"refs": [guide]}, files[1:])):
            with self.subTest(options=options):
                self.review(files, include=["app.yml"], **options)
                self.assertEqual(self.also(), [[x.path for x in listed]])

    def test_credential_files_are_never_named(self):
        self.assertIsNone(self.names("cp .env.production deploy/server.key", ".env.production", "deploy/server.key"))

    def test_each_request_lists_what_that_request_does_not_show(self):
        files = [added("a.ts", "// b.ts does the rest" + " " * 200 + "x"), added("b.ts", "// a.ts starts it" + " " * 200 + "x")]
        self.review(files, chunk_chars=300)
        shown = [({row[0] for row in data["diff"]}, data.get("also_changed")) for _, _, data in self.sent]
        self.assertEqual(shown, [({"a.ts"}, ["b.ts"]), ({"b.ts"}, ["a.ts"])])


class PartialFilesTests(Reviews):
    """Most requests hold only a part of a file, and nothing in the diff itself says so."""
    split = added("long.ts", *(f"const value{n} = {'x' * 80};" for n in range(4)))
    small = added("small.ts", "run();")

    def partial(self):
        return [(sorted({row[0] for row in data["diff"]}), data.get("partial_files"), "partial_files" in policy)
                for _, policy, data in self.sent]

    def test_each_request_names_the_files_that_go_on_in_another_one(self):
        report = self.review([self.split, self.small], chunk_chars=300)
        self.assertEqual(self.partial(), [(["long.ts"], ["long.ts"], True), (["long.ts", "small.ts"], ["long.ts"], True)])
        self.assertEqual([x.get("partial_files") for x in report["context_trace"]], [["long.ts"]] * 2)
        self.review([self.split, self.small], chunk_chars=2000)
        self.assertEqual(self.partial(), [(["long.ts", "small.ts"], None, False)])

    def test_the_second_reviewer_and_the_parts_of_a_divided_request_know_too(self):
        self.review([self.split], [finding("long.ts", 4, self.split.lines[3].text)], chunk_chars=300)
        self.assertEqual([(model, data["partial_files"]) for model, _, data in self.sent],
                         [("main", ["long.ts"]), ("main", ["long.ts"]), ("check", ["long.ts"])])
        self.assertIn("needs proof in the lines you are shown", self.sent[-1][1]["partial_files"])

    def test_what_github_or_the_limits_leave_out_counts(self):
        cut_by_github = Patch("small.ts", self.small.lines, 900, True, False)
        for file, options in ((cut_by_github, {}), (self.split, {"chunk_chars": 300, "max_diff_chars": 300})):
            with self.subTest(file=file.path):
                self.review([file], **options)
                self.assertEqual([listed for _, listed, _ in self.partial()], [[file.path]])


class ExploreTests(Project):
    """With context.explore the models can read the rest of the change, except what the project excludes."""
    review, also = Reviews.review, Reviews.also

    def test_a_file_they_can_read_is_not_called_partial(self):
        self.write({"long.ts": "".join(f"{line.text}\n" for line in PartialFilesTests.split.lines)})
        head, files = self.commit(), [PartialFilesTests.split]
        options = {"chunk_chars": 300, "context": {"explore": True}}
        self.review(files, repository=Repository(self.root, head, files, config(**options)), **options)
        self.assertEqual([data.get("partial_files") for _, _, data in self.sent], [None, None])

    def test_files_they_can_read_are_not_called_unseen(self):
        self.write({"app.yml": f"{NOTE}\n{LIMIT}\n", TEST: "expect(limit).toBe(50);\n"})
        head, files = self.commit(), [Reviews.workflow, Reviews.test]
        for exclude, listed, kept in ((["**/*.test.ts"], [TEST], 0), ([], None, 1)):
            options = {"exclude": exclude, "include": ["app.yml"], "context": {"explore": True}}
            with self.subTest(exclude=exclude):
                repository = Repository(self.root, head, files, config(**options))
                report = self.review(files, [finding(**CLAIM)], repository=repository, **options)
                self.assertEqual((self.also()[0], len(report["findings"])), (listed, kept))
                self.assertEqual("skipped_tests" in self.sent[0][1], bool(listed))


class VerdictTests(TestCase):
    run_cli = test_notice.NoticeTests.run_cli

    def test_a_wrong_claim_about_a_test_the_pr_also_updates_does_not_block_it(self):
        patch = f"@@ -1,2 +1,2 @@\n {NOTE}\n-max_items: 20\n+{LIMIT}\n"
        files = [{"filename": "app.yml", "additions": 1, "deletions": 1, "patch": patch}, entry(TEST)]
        calls = []

        def reply(model, *_):
            calls.append(model.id)
            return Reply(json.dumps({"findings": [finding(**CLAIM)]}), 1, 1)
        models = [{"id": "main", "model": "reviewer"}, {"id": "check", "model": "verifier"}]
        review = {"verify_with": "check", "exclude": ["**/*.test.ts"], "approval": {"require_addressed": False}}
        code, _, [review], notices = self.run_cli(files=files, reply=reply, models=models, **review)
        self.assertEqual((code, review["event"], review["comments"], notices, calls), (0, "APPROVE", [], [], ["main"]))
