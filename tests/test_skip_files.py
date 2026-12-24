"""review.skip_files: tests and generated files stay out of the model review, and nobody is told otherwise."""
from contextlib import nullcontext
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest import TestCase

from codemurphy.config import ConfigError, load_config
from codemurphy.diff import eligible_changes, make_batches, parse_patch, scan_coverage
from codemurphy.github import PublicationWithheld, _require_formal_review
from codemurphy.render import markdown
from codemurphy.review import run_review
from codemurphy.telemetry import REVIEW_EVENT, review_events

import test_notice
from test_github import REPO
from test_notice import entry
from test_review_stages import added, answer, config, finding

BOTH = ["tests", "generated"]


class KindTests(TestCase):
    def test_paths(self):
        both = load_config({"review": {"skip_files": BOTH}})
        for kind, paths in {
                "tests": ("tests/a.ts", "src/test/java/A.java", "src/a.test.tsx", "pkg/a_test.go", "test_a.py", "a/conftest.py",
                          "app/__mocks__/api.ts", "web/cart.cy.ts", "src/CartTest.java", "spec/cart_spec.rb"),
                "generated": ("yarn.lock", "apps/web/pnpm-lock.yaml", "desktop/src-tauri/Cargo.lock", "go.sum", "a/app.min.js",
                              "src/routeTree.gen.ts", "api/v1/user.pb.go", "vendor/x/y.go", "tests/__snapshots__/a.test.ts.snap"),
                None: ("src/latest.ts", "src/testing.ts", "contest/a.ts", "spec/openapi.yaml", "src/vendor/pay.ts",
                       "fixtures/seed.sql", "dist/a.js", "src/generator.ts", "package.json", "Cargo.toml")}.items():
            for path in paths:
                with self.subTest(path=path):
                    self.assertEqual(both.skipped(path), kind)
        self.assertIsNone(load_config({"review": {"skip_files": ["generated"]}}).skipped("tests/a.ts"))
        self.assertIsNone(load_config().skipped("yarn.lock"))

    def test_bad_values_are_refused(self):
        for value in (["docs"], ["tests", "tests"], "tests", [["tests"]], True):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                load_config({"review": {"skip_files": value}})


class BatchTests(TestCase):
    cfg = load_config({"review": {"skip_files": BOTH}})

    def plan(self, *files, cfg=None):
        batches, coverage = make_batches(files, cfg or self.cfg)
        self.assertEqual(coverage["eligible_lines"], eligible_changes(files, cfg or self.cfg))
        return sorted({line.path for batch in batches for line in batch}), coverage

    def test_the_rest_of_the_change_is_reviewed(self):
        files = [added("src/a.ts", "a"), added("src/a.test.ts", "t", "u"), added("yarn.lock", "x", "y", "z")]
        paths, coverage = self.plan(*files)
        self.assertEqual((paths, coverage["skipped_files"], coverage["skipped_lines"]),
                         (["src/a.ts"], {"generated": 1, "tests": 1}, 5))
        self.assertEqual((coverage["files"], coverage["excluded_files"], coverage["partial"]), (3, 0, False))
        paths, coverage = self.plan(*files, cfg=load_config())
        self.assertEqual(len(paths), 3)
        self.assertNotIn("skipped_files", coverage)

    def test_a_change_made_of_tests_is_still_reviewed(self):
        paths, coverage = self.plan(added("src/a.test.ts", "t"), added("yarn.lock", "x"))
        self.assertEqual((paths, coverage["skipped_files"]), (["src/a.test.ts"], {"generated": 1}))
        paths, coverage = self.plan(added("yarn.lock", "x"))
        self.assertEqual((paths, coverage["eligible_lines"]), ([], 0))

    def test_source_code_moved_into_tests_is_reviewed(self):
        moved = replace(added("tests/a.ts", "a"), previous_path="src/a.ts")
        kept = replace(added("tests/b.ts", "b"), previous_path="old/b.test.ts")
        self.assertEqual(self.plan(moved, kept)[0], ["tests/a.ts"])

    def test_a_lockfile_without_a_patch_does_not_make_the_review_partial(self):
        huge = parse_patch("Cargo.lock", None, 9000)
        self.assertTrue(self.plan(added("src/a.rs", "a"), huge, cfg=load_config())[1]["partial"])
        _, coverage = self.plan(added("src/a.rs", "a"), huge)
        self.assertEqual((coverage["partial"], coverage["unreviewable_files"], coverage["skipped_lines"]), (False, 0, 9000))
        # The credential check has no such rule: it says what it could not read.
        self.assertTrue(scan_coverage([huge], self.cfg)["partial"])


class ReviewTests(TestCase):
    files = [added("src/a.ts", "run();"), added("src/a.test.ts", "const key = 'ghp_" + "a1B2" * 9 + "';")]

    def review(self, files=None, **options):
        self.sent = []

        def provider(model, system, data, timeout, **_):
            self.sent.append((model.id, system, json.loads(data)))
            if model.id == "main":
                return answer(findings=[finding("src/a.ts", 1, "run();")])
            return answer(confirmed=[])
        return run_review(config(**options), files or self.files, provider=provider)

    def test_the_models_do_not_see_the_tests_and_are_told_not_to_miss_them(self):
        report = self.review(skip_files=BOTH)
        for _, system, data in self.sent:
            policy = json.loads(system.rsplit("Trusted project policy:\n", 1)[1])
            self.assertIn("Do not report missing", policy["skipped_tests"])
            self.assertNotIn("tests", policy["rubric"])
            self.assertEqual({row[0] for row in data.get("input", data)["diff"]}, {"src/a.ts"})
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Left out by `review.skip_files`: 1 test file(s), with 1 changed lines.", markdown(report))
        # A credential in a test is still a credential.
        self.assertEqual([x["path"] for x in report["findings"]], ["src/a.test.ts"])
        [event] = [x for x in review_events(report, command="review", exit_code=0, duration_ms=1, environ={}) if
                   x["event"] == REVIEW_EVENT]
        self.assertEqual((event["properties"]["skipped_files"], event["properties"]["skipped_lines"]), (1, 1))

    def test_nothing_is_said_when_no_test_was_left_out(self):
        for options, files in (({}, None), ({"skip_files": BOTH}, self.files[:1]), ({"skip_files": BOTH}, self.files[1:]),
                               ({"skip_files": ["generated"]}, [*self.files, added("yarn.lock", "x")])):
            with self.subTest(options=options):
                self.review(files, **options)
                policy = json.loads(self.sent[0][1].rsplit("Trusted project policy:\n", 1)[1])
                self.assertNotIn("skipped_tests", policy)
                self.assertIn("tests", policy["rubric"])


class GitHubTests(TestCase):
    run_cli = test_notice.NoticeTests.run_cli
    files = [entry("src/a.ts"), entry("src/a.test.ts", 30), {**entry("Cargo.lock", 9000), "patch": None}]

    def test_the_verdict_says_what_was_left_out(self):
        code, _, [review], notices = self.run_cli(files=self.files, skip_files=BOTH, max_changed_lines=20)
        self.assertEqual((code, review["event"], notices), (0, "APPROVE", []))
        self.assertIn("Fora da revisão por `review.skip_files`: 1 arquivo(s) gerado(s) e 1 arquivo(s) de teste, com 9030 "
                      "linhas alteradas.", review["body"])
        code, _, [review], _ = self.run_cli(files=self.files[:1], skip_files=BOTH)
        self.assertNotIn("skip_files", review["body"])

    def test_without_a_score_the_verdict_still_needs_every_file(self):
        target = SimpleNamespace(diff_base="b", target=SimpleNamespace(draft=False, head_repo=REPO))
        files = [added("src/a.ts", "a"), added("src/a.test.ts", "t")]
        for skip_files, error in (([], None), (BOTH, "excluded")):
            cfg = config(skip_files=skip_files)
            report = run_review(cfg, files, provider=lambda *_, **__: answer(findings=[]), formal=True)
            with self.subTest(error=error), (self.assertRaisesRegex(PublicationWithheld, error) if error else nullcontext()):
                _require_formal_review(target, report, cfg, "primary")

    def test_a_change_of_generated_files_alone_names_the_rule(self):
        code, _, reviews, [(_, _, body)] = self.run_cli(files=self.files[2:], skip_files=BOTH)
        self.assertEqual((code, reviews), (2, []))
        self.assertIn("pelas regras `review.include`, `review.exclude` e `review.skip_files` do projeto", body)
