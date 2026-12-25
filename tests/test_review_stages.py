"""Grouping, checklists, correction round, fact check, plan and second round of a review."""
from dataclasses import replace
import json
from unittest import TestCase

from codemurphy.checklists import CHECKLISTS, checklists_for
from codemurphy.config import ConfigError, load_config
from codemurphy.diff import make_batches, parse_patch
from codemurphy.factcheck import find_evidence, judge
from codemurphy.github import PublicationWithheld, _require_formal_review
from codemurphy.grouping import MAX_GROUP_FILES, related_groups, subject
from codemurphy.plan import for_paths, parse as parse_plan
from codemurphy.providers import ModelError, Reply, ToolCall
from codemurphy.review import config_fingerprint, run_review

from test_explore import Project


def added(path, *lines):
    return parse_patch(path, f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + line for line in lines))


def config(*, two=True, context=None, same=False, **review):
    models = [{"id": "main", "model": "a", "api_key_env": None}]
    if two:
        models.append({"id": "check", "model": "a" if same else "b", "api_key_env": None})
        review = {"verify_with": "check", **review}
    return load_config({"models": models, "review": review, "context": context or {}})


def finding(path="a.ts", line=1, quote="const a = 1;", **changes):
    return {"path": path, "side": "RIGHT", "line": line, "quote": quote, "category": "correctness",
            "severity": "high", "confidence": .9, "title": "Wrong value", "detail": "It breaks.",
            "suggestion": "Fix it.", "citations": [], **changes}


def answer(**data):
    return Reply(json.dumps(data), 10, 5)


class GroupingTests(TestCase):
    def test_subject_ignores_test_affixes(self):
        self.assertEqual({subject(p) for p in ("src/cart.ts", "src/cart.test.ts", "tests/test_cart.py", "cart.spec.tsx",
                                               "cart.d.ts")}, {"cart"})
        self.assertEqual(subject(".gitignore"), ".gitignore")

    def groups(self, *files):
        return [[file.path for file in group] for group in related_groups(files)]

    def test_test_and_importer_join_their_subject_and_the_rest_stays_apart(self):
        self.assertEqual(self.groups(added("a/cart.ts", "export const x = 1;"), added("b/other.ts", "const y = 1;"),
                                     added("a/__tests__/cart.test.ts", "it('x');"),
                                     added("c/page.ts", "import { x } from '../a/cart';")),
                         [["a/cart.ts", "a/__tests__/cart.test.ts", "c/page.ts"], ["b/other.ts"]])

    def test_generic_names_do_not_join_distant_files(self):
        self.assertEqual(len(self.groups(added("a/index.ts", "x"), added("b/index.ts", "y"))), 2)
        self.assertEqual(len(self.groups(added("a/index.ts", "x"), added("a/index.test.ts", "y"))), 1)

    def test_a_group_has_a_maximum(self):
        files = [added("lib/core.ts", "x"), *(added(f"m/f{i}.ts", "import '../lib/core';") for i in range(30))]
        self.assertEqual(max(map(len, self.groups(*files))), MAX_GROUP_FILES)

    def test_batches_keep_a_group_whole_without_losing_coverage(self):
        filler = [f"const v{i} = {i};" for i in range(12)]
        files = [added("a.ts", *filler), added("z.ts", *filler), added("a.test.ts", *filler)]
        grouped = config(two=False, chunk_chars=1150, group_files=True)
        batches, coverage = make_batches(files, grouped)
        self.assertEqual([sorted({x.path for x in b}) for b in batches], [["a.test.ts", "a.ts"], ["z.ts"]])
        plain, before = make_batches(files, replace(grouped, group_files=False))
        self.assertEqual(sum(any(x.path == "a.test.ts" for x in batch) for batch in plain), 2)
        self.assertEqual(coverage["reviewed_lines"], before["reviewed_lines"])

    def test_grouping_never_reviews_fewer_lines(self):
        files = [added(f"d/f{i}.ts", *[f"const v{j} = {j};" for j in range(9)]) for i in range(12)]
        for limit in range(1, 8):
            options = config(two=False, chunk_chars=600, max_batches=limit, group_files=True)
            _, grouped = make_batches(files, options)
            _, plain = make_batches(files, replace(options, group_files=False))
            self.assertGreaterEqual(grouped["reviewed_lines"], plain["reviewed_lines"])


class ChecklistTests(TestCase):
    def test_selected_by_the_files_of_the_batch(self):
        names = [x["name"] for x in checklists_for(["web/App.tsx", ".github/workflows/ci.yml"])]
        self.assertEqual(names, ["typescript", "react", "github-actions"])
        self.assertEqual(checklists_for(["README.md"]), [])
        self.assertEqual(len({name for name, *_ in CHECKLISTS}), len(CHECKLISTS))

    def test_only_reach_the_prompt_when_enabled(self):
        for on in (False, True):
            seen = []
            run_review(config(two=False, checklists=on), [added("a.rs", "let a = 1;")],
                       provider=lambda m, system, d, t: (seen.append(system), answer(findings=[]))[1])
            self.assertEqual('"name": "rust"' in seen[0], on)
            self.assertNotIn('"name": "python"', seen[0])


class RepairTests(TestCase):
    files = [added("a.ts", "const a = 1;", "const b = 2;", "}", "}")]

    def run_with(self, *replies, **review):
        seen, queue = [], list(replies)

        def provider(model, system, data, timeout, **options):
            seen.append((system, json.loads(data), options))
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return answer(findings=reply)
        return run_review(config(two=False, **{"repair_findings": True, **review}), self.files, provider=provider), seen

    def test_a_unique_quote_fixes_the_line_without_a_request(self):
        report, seen = self.run_with([finding(line=99, quote="const b = 2;")])
        self.assertEqual([(x["line"], x["evidence"]) for x in report["findings"]], [(2, "const b = 2;")])
        self.assertEqual(len(seen), 1)

    def test_the_model_corrects_what_failed_and_nothing_else(self):
        fixed = finding(line=1, correction=1)
        report, seen = self.run_with([finding(line=9, quote="}"), finding(line=2, quote="const b = 2;")],
                                     [fixed, finding(line=3, quote="}", title="Smuggled")])
        self.assertEqual(sorted(x["line"] for x in report["findings"]), [1, 2])
        system, data, _ = seen[1]
        self.assertIn("Correction round", system)
        self.assertEqual([(x["correction"], x["problem"]) for x in data["corrections"]], [(1, "unknown_diff_anchor")])
        stats = report["models"]["main"]
        self.assertEqual((stats["repaired"], stats["rejected"], stats["requests"]), (1, 0, 1))
        self.assertEqual((stats["input_tokens"], stats["output_tokens"]), (20, 10))

    def test_uncorrected_findings_keep_their_rejection(self):
        for second in ([], [finding(line=9, quote="}", correction=1)], ModelError("HTTP 500")):
            report, _ = self.run_with([finding(line=9, quote="}")], second)
            stats = report["models"]["main"]
            self.assertEqual((stats["rejected_reasons"], stats["failed_requests"]), ({"unknown_diff_anchor": 1}, 0))
            self.assertNotIn("repaired", stats)

    def test_off_by_default(self):
        report, seen = self.run_with([finding(line=9, quote="}")], repair_findings=False)
        self.assertEqual((report["findings"], len(seen)), ([], 1))

    def test_strict_schema_asks_for_the_correction_number(self):
        base = config(two=False, repair_findings=True)
        base = replace(base, models=(replace(base.models[0], json_schema=True),))
        schemas = []

        def provider(model, system, data, timeout, *, schema):
            schemas.append(schema["properties"]["findings"]["items"])
            return answer(findings=[finding(line=9, quote="}")])
        run_review(base, self.files, provider=provider)
        self.assertEqual(["correction" in x["required"] for x in schemas], [False, True])

    def test_anchored_findings_are_corrected_by_anchor(self):
        texts = {k: "Text." for k in ("trigger", "impact", "verification", "before_behavior")}
        bad = {**finding(), **texts, "anchor_id": "D77"}
        report, _ = self.run_with([bad], [{**bad, "anchor_id": "D2", "correction": 1}],
                                  structured_comments=True, anchored_evidence=True)
        self.assertEqual([x["line"] for x in report["findings"]], [2])


class FactCheckTests(TestCase):
    files = [added("a.ts", "const a = 1;", "socket.on('error', close);", "}")]

    def check(self, row, *, confidence=.9, policy="refute", **review):
        def provider(model, system, data, timeout):
            if model.id == "main":
                return answer(findings=[finding(confidence=confidence)])
            [candidate] = json.loads(data)["candidates"]
            if row is None:
                return answer(verdicts=[])
            return answer(verdicts=[{"id": candidate["id"], "reason": "It is handled.", **row}])
        return run_review(config(verify_policy=policy, **review), self.files, provider=provider,
                          formal=confidence < .7)

    def test_only_a_real_line_refutes(self):
        real = {"path": "a.ts", "line": 7, "quote": "2| socket.on('error', close);"}
        report = self.check({"verdict": "refuted", "evidence": real})
        self.assertEqual(report["findings"], [])
        [refuted] = report["verification"]["refuted"]
        self.assertEqual(refuted["evidence"], {"path": "a.ts", "line": 2, "quote": "socket.on('error', close);"})
        self.assertEqual(report["verification"]["rejected_reasons"], {"refuted_by_verifier": 1})
        for quote in ("socket.on('close', close);", "}", "", None):
            report = self.check({"verdict": "refuted", "evidence": {**real, "quote": quote}})
            self.assertEqual(len(report["findings"]), 1, quote)
            self.assertEqual(len(report["verification"]["unproven_ids"]), 1)

    def test_doubt_or_silence_keeps_the_finding(self):
        for row in ({"verdict": "unproven"}, {"verdict": "confirmed"}, None):
            self.assertEqual(len(self.check(row)["findings"]), 1)

    def test_a_low_confidence_finding_needs_a_confirmation(self):
        for verdict, kept in (("unproven", 0), ("confirmed", 1)):
            report = self.check({"verdict": verdict}, confidence=.5)
            self.assertEqual((len(report["findings"]), len(report["verification"]["unresolved_ids"])), (kept, 1 - kept))

    def test_a_malformed_answer_is_a_failed_verification(self):
        for answered in ({}, {"verdicts": {"id": "x"}}, []):
            with self.assertRaises(ModelError):
                judge(answered, {}, lambda path, side: ())
        self.assertIsNone(find_evidence({"path": 1}, lambda path, side: ()))

    def test_a_wrong_row_counts_as_silence_about_its_finding_only(self):
        self.assertEqual(self.check({"verdict": "maybe"})["verification"]["failed_requests"], 0)
        items = {key: finding(id=key) for key in "ab"}
        real = {"path": "a.ts", "line": 2, "quote": "socket.on('error', close);"}
        refuted = {"verdict": "refuted", "reason": "Handled.", "evidence": real}
        rows = [{"id": "zz", **refuted}, "junk", {"id": ["a"]}, {"id": "a", **refuted}, {"id": "b", **refuted},
                {"id": "b", "verdict": "confirmed"}]
        kept, disproved, reasons = judge({"verdicts": rows}, items, lambda path, side: [(2, "socket.on('error', close);")])
        self.assertEqual([(x["id"], x["verdict"]) for x in kept], [("b", "unproven")])
        self.assertEqual(([x["id"] for x in disproved], reasons), (["a"], {"refuted_by_verifier": 1}))

    def test_same_model_needs_an_explicit_policy_and_cannot_decide_alone(self):
        with self.assertRaisesRegex(ConfigError, "different model"):
            config(same=True)
        cfg = config(same=True, verify_policy="confirm")
        self.assertTrue(cfg.same_model_verifier())
        self.assertFalse(config().same_model_verifier())
        report = {"mode": "primary", "models": {}, "verification": {"reviewer": "check"}}
        target = type("Pull", (), {"target": type("Target", (), {"draft": False, "head_repo": "o/r"})(), "diff_base": "b"})()
        with self.assertRaisesRegex(PublicationWithheld, "different model"):
            _require_formal_review(target, report, cfg, "primary")


class FactCheckWithRepositoryTests(Project):
    def test_the_verifier_gets_the_candidate_file_and_may_quote_unchanged_code(self):
        seen = {}

        def provider(model, system, data, timeout, *, tools=None):
            data = json.loads(data if isinstance(data, str) else data[0]["content"])
            if model.id == "main":
                body = {"findings": [finding("src/cart.ts", 2, "export const size = (c) => total(c.items);")]}
            else:
                seen.update(data)
                body = {"verdicts": [{"id": data["candidates"][0]["id"], "verdict": "refuted", "reason": "Guarded.",
                                      "evidence": {"path": "src/total.ts", "line": 2,
                                                   "quote": "if (!items) return 0;"}}]}
            return Reply("", 1, 1, tool_calls=(ToolCall("1", "submit_review", json.dumps(body)),), message={})
        cfg = config(verify_policy="refute", context={"explore": True})
        repository = self.repository()
        report = run_review(cfg, self.files, provider=provider, repository=repository)
        self.assertIn("1|import { total } from './total';", seen["candidate_files"][0])
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["verification"]["refuted"][0]["evidence"]["path"], "src/total.ts")


class LargeChangeTests(TestCase):
    files = [added("a.ts", "const a = 1;", "const b = 2;"), added("b.ts", "const c = 3;")]

    def review(self, provider, files=None, **large):
        cfg = config(large_changes={"min_lines": 3, **large})
        return run_review(cfg, files or self.files, provider=provider)

    @staticmethod
    def confirm(data):
        return answer(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in json.loads(data)["candidates"]])

    def test_plan_reaches_the_batches_as_questions(self):
        seen = []

        def provider(model, system, data, timeout):
            if "You plan a code review" in system:
                return answer(summary="Moves a value.", risks=[
                    {"paths": ["a.ts", "missing.ts"], "question": "Is a still read?", "check": "readers"},
                    {"paths": ["missing.ts"], "question": "No", "check": ""}, "junk"])
            seen.append((system, json.loads(data)))
            return answer(findings=[])
        report = self.review(provider, second_round=False)
        plan = {"summary": "Moves a value.",
                "risks": [{"paths": ["a.ts"], "question": "Is a still read?", "check": "readers"}]}
        self.assertEqual((seen[0][1]["plan"], report["plan"]), (plan, plan))
        self.assertIn("questions to check", seen[0][0])
        stats = report["models"]["main"]
        self.assertEqual((stats["requests"], stats["extra_requests"], stats["input_tokens"]), (1, 1, 20))

    def test_a_failed_plan_only_warns(self):
        def provider(model, system, data, timeout):
            return answer(nothing=1) if "You plan a code review" in system else answer(findings=[])
        report = self.review(provider, second_round=False)
        self.assertIn("without a plan", report["warnings"][0])
        self.assertEqual(report["models"]["main"]["failed_requests"], 0)
        self.assertNotIn("plan", report)

    def test_small_changes_get_no_extra_pass(self):
        calls = []
        report = self.review(lambda m, system, d, t: (calls.append(system), answer(findings=[]))[1], self.files[1:])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("second_round", report)

    def test_second_round_adds_only_new_findings_and_verifies_them(self):
        verified = []

        def provider(model, system, data, timeout):
            if model.id == "check":
                verified.extend(x["title"] for x in json.loads(data)["candidates"])
                return self.confirm(data)
            if "Second pass" in system:
                self.assertEqual([x["title"] for x in json.loads(data)["already_reported"]], ["Wrong value"])
                return answer(findings=[finding(title="Same thing in other words"),
                                        finding("b.ts", 1, "const c = 3;", title="Missed")])
            return answer(findings=[finding()])
        report = self.review(provider, plan=False)
        self.assertEqual(sorted(verified), ["Missed", "Wrong value"])
        self.assertEqual(report["second_round"], {"requests": 1, "failed_requests": 0, "new_findings": 1})
        self.assertEqual(report["context_trace"][0]["second_round"], {"status": "completed"})
        self.assertEqual(len(report["findings"]), 2)

    def test_a_failed_second_round_keeps_the_first(self):
        def provider(model, system, data, timeout):
            if model.id == "check":
                return self.confirm(data)
            if "Second pass" in system:
                raise ModelError("HTTP 400")
            return answer(findings=[finding()])
        report = self.review(provider, plan=False)
        self.assertEqual((len(report["findings"]), report["models"]["main"]["failed_requests"],
                          report["models"]["main"]["failed_extra_requests"]), (1, 0, 1))
        self.assertIn("second round failed", report["warnings"][0])

    def test_plan_text_is_bounded_and_scoped(self):
        plan = parse_plan({"summary": 5, "risks": [{"paths": ["a"], "question": "q" * 900}] * 30}, {"a"})
        self.assertEqual((plan["summary"], len(plan["risks"]), len(plan["risks"][0]["question"])), ("", 20, 400))
        self.assertEqual(for_paths(plan, ["b"])["risks"], [])
        with self.assertRaises(ModelError):
            parse_plan([], {"a"})


class ConfigTests(TestCase):
    def test_invalid_combinations(self):
        for review in ({"verify_policy": "refute"}, {"large_changes": {"second_round": True}}, {"group_files": 1},
                       {"checklists": "yes"}, {"repair_findings": None}, {"large_changes": {"min_lines": 0}},
                       {"large_changes": {"x": 1}}, {"large_changes": {"plan": 1}}):
            with self.assertRaises(ConfigError, msg=review):
                config(two=False, **review)
        with self.assertRaises(ConfigError):
            config(verify_policy="maybe")
        self.assertFalse(config(two=False, large_changes=True).large_changes.second_round)
        self.assertTrue(config(large_changes=True).large_changes.second_round)

    def test_fingerprint_changes_only_when_an_option_is_on(self):
        base = config_fingerprint(config())
        self.assertEqual(base, config_fingerprint(config(group_files=False, checklists=False, repair_findings=False,
                                                         large_changes=False, verify_policy="confirm")))
        for review in ({"group_files": True}, {"checklists": True}, {"repair_findings": True}, {"large_changes": True},
                       {"verify_policy": "refute"}):
            self.assertNotEqual(base, config_fingerprint(config(**review)))
