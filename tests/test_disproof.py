"""The second reviewer dismisses a finding with a line of code, and a slip in its answer costs only one finding."""
import json
from unittest import TestCase

from codemurphy.context import Reference
from codemurphy.diff import parse_patch
from codemurphy.explore import ToolError
from codemurphy.factcheck import code_sources, confirm, find_evidence
from codemurphy.providers import ModelError, Reply
from codemurphy.render import markdown, verdict_summary
from codemurphy.review import run_review
import test_notice
from test_github import HEAD
from test_review_stages import added, answer, config, finding

GUARD = "if (!cart) return empty();"
PATCH = parse_patch("src/cart.ts", f"@@ -1,3 +1,4 @@\n-if (cart === null) throw missing();\n+{GUARD}\n+// the caller checks the cart\n"
                                   " const items = cart.items;\n+return total(items);\n-return sum(items);")
CLAIM = finding("src/cart.ts", 4, "return total(items);", title="Crash on an empty cart", id="claim")


def refute(line, quote, path="src/cart.ts", identifier="claim", **evidence):
    return {"id": identifier, "reason": "It is guarded.", "evidence": {"path": path, "line": line, "quote": quote, **evidence}}


class EvidenceTests(TestCase):
    """What counts as the line that disproves a finding."""

    def found(self, line, quote, path="src/cart.ts", *, refs=(), repository=None, changed=(), **evidence):
        sources = code_sources(PATCH.lines, refs, repository, changed)
        row = find_evidence(refute(line, quote, path, **evidence)["evidence"], sources)
        return row and (row["path"], row.get("side", "RIGHT"), row["line"])

    def test_a_real_line_counts_also_when_it_was_miscounted(self):
        for line, quote in ((1, GUARD), (9, GUARD), (None, "1| " + GUARD), (1, "+" + GUARD), (1, "(!cart) return empty()")):
            self.assertEqual(self.found(line, quote), ("src/cart.ts", "RIGHT", 1), (line, quote))
        self.assertEqual(self.found(1, GUARD, "./src/cart.ts"), ("src/cart.ts", "RIGHT", 1))
        self.assertEqual(self.found(3, "const items = cart.items;"), ("src/cart.ts", "RIGHT", 3))

    def test_an_invented_or_empty_line_does_not(self):
        for line, quote in ((1, "if (!cart) return null;"), (1, ""), (1, "}"), (1, None), (9, "(!cart) return empty()")):
            self.assertIsNone(self.found(line, quote), (line, quote))
        self.assertIsNone(self.found(1, GUARD, "src/other.ts"))

    def test_a_removed_line_is_not_taken_for_one_still_there(self):
        removed = "if (cart === null) throw missing();"
        self.assertIsNone(self.found(1, removed))
        self.assertEqual(self.found(1, removed, side="LEFT"), ("src/cart.ts", "LEFT", 1))
        self.assertIsNone(self.found(1, GUARD, side="LEFT"))

    def test_a_removed_line_that_comes_back_in_another_place_is_not_gone(self):
        moved = parse_patch("a.py", "@@ -1,3 +1,3 @@\n-check(user)\n-log(user)\n run(user)\n+if user:\n+    check(user)")
        found = {line: find_evidence({"path": "a.py", "side": "LEFT", "line": line, "quote": quote}, code_sources(moved.lines, ()))
                 for line, quote in ((1, "check(user)"), (2, "log(user)"))}
        self.assertEqual((found[1], found[2]["line"]), (None, 2))

    def test_a_comment_only_says_what_someone_believes(self):
        self.assertIsNone(self.found(2, "// the caller checks the cart"))

    def test_the_context_counts_only_for_files_this_change_leaves_alone(self):
        refs = [Reference("project:1", "project", "a" * 40, path, "export const limit = 10;\nexport const max = 20;", start_line=5)
                for path in ("src/limits.ts", "src/cart.ts", "src/late.ts")]
        self.assertEqual(self.found(5, "export const max = 20;", "src/limits.ts", refs=refs), ("src/limits.ts", "RIGHT", 6))
        # The context has these two as they were before the change.
        self.assertIsNone(self.found(5, "export const max = 20;", refs=refs))
        self.assertIsNone(self.found(5, "export const max = 20;", "src/late.ts", refs=refs, changed=["src/late.ts"]))

    def test_the_file_after_the_change_counts_when_it_can_be_read(self):
        class Files:
            patches = {"src/late.ts": added("src/late.ts", "const late = true;")}

            def lines(self, path):
                if path != "src/limits.ts":
                    raise ToolError("no such file")
                return ("export const limit = 10;",)
        self.assertEqual(self.found(1, "export const limit = 10;", "src/limits.ts", repository=Files()),
                         ("src/limits.ts", "RIGHT", 1))
        self.assertEqual(self.found(1, "const late = true;", "src/late.ts", repository=Files()), ("src/late.ts", "RIGHT", 1))
        self.assertIsNone(self.found(1, "const gone = true;", "src/gone.ts", repository=Files()))


class ConfirmTests(TestCase):
    """How one answer is read."""

    def read(self, *candidates, confirmed=(), refuted=(), anchored=False):
        items = {x["id"]: {"evidence": x["quote"], **x} for x in candidates or (CLAIM,)}
        kept, disproved, unclear = confirm({"confirmed": list(confirmed), "refuted": list(refuted)}, items,
                                           code_sources(PATCH.lines, ()), anchored=anchored)
        return [x["id"] for x in kept], [x["id"] for x in disproved], sorted(unclear)

    def test_a_proved_line_settles_the_finding(self):
        self.assertEqual(self.read(refuted=[refute(1, GUARD)]), ([], ["claim"], []))
        self.assertEqual(self.read(refuted=[refute(1, "if (!cart) return null;")]), ([], [], []))

    def test_the_removed_line_of_the_finding_itself_is_no_reply_to_it(self):
        lost = finding("src/cart.ts", 1, "if (cart === null) throw missing();", side="LEFT", id="lost")
        row = refute(1, lost["quote"], identifier="lost", side="LEFT")
        self.assertEqual(self.read(lost, refuted=[row]), ([], [], []))
        self.assertEqual(self.read({**lost, "line": 4, "quote": "return sum(items);"}, refuted=[row]), ([], ["lost"], []))

    def test_a_mistyped_id_does_not_matter_when_the_quote_names_the_finding(self):
        other = finding("src/cart.ts", 1, GUARD, id="other")
        row = {"id": "claim!", "quote": "return total(items);"}
        self.assertEqual(self.read(CLAIM, other, confirmed=[row]), (["claim"], [], []))
        # With two findings about the same line, or no line, it could be any that got no answer.
        twin = {**CLAIM, "id": "twin"}
        self.assertEqual(self.read(CLAIM, twin, confirmed=[row]), ([], [], ["claim", "twin"]))
        self.assertEqual(self.read(CLAIM, twin, other, confirmed=[{"id": "twin", "quote": CLAIM["quote"]}, "junk"],
                                   refuted=[refute(3, "const items = cart.items;", identifier="other")]),
                         (["twin"], ["other"], ["claim"]))

    def test_a_confirmation_without_its_line_or_with_a_refutation_is_unclear(self):
        self.assertEqual(self.read(confirmed=[{"id": "claim", "quote": "save(items);"}]), ([], [], ["claim"]))
        self.assertEqual(self.read(confirmed=[{"id": "claim"}]), ([], [], ["claim"]))
        self.assertEqual(self.read(confirmed=[{"id": "claim", "quote": CLAIM["quote"]}], refuted=[refute(1, GUARD)]),
                         ([], [], ["claim"]))
        # A second, wrong row does not take back a right one.
        self.assertEqual(self.read(confirmed=[{"id": "claim", "quote": "x"}, {"id": "claim", "quote": CLAIM["quote"]}]),
                         (["claim"], [], []))

    def test_with_anchored_evidence_only_the_id_counts(self):
        self.assertEqual(self.read(confirmed=[{"id": "claim"}], anchored=True), (["claim"], [], []))
        self.assertEqual(self.read(confirmed=[{"id": "claim!", "quote": CLAIM["quote"]}], anchored=True), ([], [], ["claim"]))

    def test_wrong_refutations_say_nothing(self):
        for row in ("junk", {}, {"id": ["claim"]}, {"id": "claim"}, {"id": "claim", "evidence": []}, refute(1, GUARD, identifier="x")):
            self.assertEqual(self.read(refuted=[row]), ([], [], []), row)

    def test_only_a_wrong_envelope_fails_the_request(self):
        for envelope in ([], {}, {"confirmed": {}}, {"confirmed": [], "refuted": "none"}):
            with self.assertRaises(ModelError):
                confirm(envelope, {}, None)
        # A model that does not write the new list still gives the answer it gave before.
        self.assertEqual(confirm({"confirmed": []}, {"claim": CLAIM}, None), ([], [], set()))


class DisprovedReviewTests(TestCase):
    files = [added("a.ts", "const a = 1;", "socket.on('error', close);", "const token = read();")]
    LISTENER = {"path": "a.ts", "side": "RIGHT", "line": 2, "quote": "socket.on('error', close);"}

    def review(self, *findings, formal=True, config_changes=None, **rows):
        """`rows` maps a title to what the second reviewer answers about that finding."""
        def provider(model, system, data, timeout):
            if model.id == "main":
                return answer(findings=list(findings))
            data, reply = json.loads(data), {"confirmed": [], "refuted": []}
            for item in data["candidates"]:
                kind, row = rows.get(item["title"], (None, None))
                if kind:
                    reply[kind].append({"id": item["id"], **row})
            return answer(**reply)
        return run_review(config(**(config_changes or {})), self.files, provider=provider, formal=formal)

    def test_a_disproved_serious_finding_no_longer_holds_the_approval(self):
        issue = finding(title="Leak")
        open_ = self.review(issue)
        self.assertEqual((len(open_["verification"]["unresolved_ids"]), open_["verification"]["refuted"]), (1, []))
        closed = self.review(issue, Leak=("refuted", {"reason": "Handled below.", "evidence": self.LISTENER}))
        found = closed["verification"]
        self.assertEqual((found["unresolved_ids"], closed["findings"], found["failed_requests"]), ([], [], 0))
        self.assertEqual([(x["reason"], x["evidence"]["line"]) for x in found["refuted"]], [("Handled below.", 2)])
        self.assertEqual(found["rejected_reasons"], {"refuted_by_verifier": 1})
        invented = self.review(issue, Leak=("refuted", {"reason": "Sure.", "evidence": {**self.LISTENER, "quote": "never();"}}))
        self.assertEqual(len(invented["verification"]["unresolved_ids"]), 1)

    def test_a_long_reason_ends_at_a_whole_word_and_shows_that_it_was_cut(self):
        for reason in ("The listener is registered in the next line. " * 12, "x" * 500):
            report = self.review(finding(title="Leak"), Leak=("refuted", {"reason": reason, "evidence": self.LISTENER}))
            [entry] = report["verification"]["refuted"]
            kept = entry["reason"].removesuffix("…")
            self.assertNotEqual(kept, entry["reason"])
            self.assertTrue(360 < len(entry["reason"]) <= 400, len(entry["reason"]))
            self.assertTrue(reason.startswith(kept + (" " if " " in reason else "x")), kept[-30:])

    def test_an_unclear_answer_costs_one_finding_and_holds_the_approval_for_it(self):
        issues = [finding(title="One"), finding(line=3, quote="const token = read();", title="Two", severity="medium")]
        report = self.review(*issues, One=("confirmed", {"quote": "const a = 1;"}), Two=("confirmed", {"quote": "read(token)"}))
        found = report["verification"]
        [two] = [x["id"] for x in report["candidates"]["main"] if x["title"] == "Two"]
        self.assertEqual(([x["title"] for x in report["findings"]], found["unclear_ids"], found["unresolved_ids"]),
                         (["One"], [two], [two]))
        self.assertEqual((found["failed_requests"], found["rejected_reasons"]), (0, {"unclear_verifier_answer": 1}))
        self.assertNotIn("unclear_ids", self.review(*issues)["verification"])
        # A medium finding the second reviewer leaves out is only not confirmed.
        self.assertEqual(self.review(issues[1])["verification"]["unresolved_ids"], [])

    def test_the_run_summary_shows_the_line_and_a_comment_review_only_the_count(self):
        rows = {"Leak": ("refuted", {"reason": "Handled *below*.", "evidence": self.LISTENER})}
        shown = "- a\\.ts:1 · **Leak** (high): Handled \\*below\\*\\. Line: a\\.ts:2 · socket\\.on\\('error', close\\);"
        for formal, summary, visible in ((True, True, True), (True, False, True), (False, True, False), (False, False, True)):
            text = markdown(self.review(finding(title="Leak"), formal=formal, **rows), summary=summary)
            self.assertIn("1 finding(s) were disproved by a line of the code.", text)
            self.assertEqual(shown in text, visible, (formal, summary))
        report = self.review(finding(title="Leak"), **rows)
        report["private_context"] = True
        self.assertNotIn("Leak", markdown(report, summary=True))

    def test_the_verdict_names_the_serious_ones_and_counts_the_rest(self):
        rows = {f"T{i}": ("refuted", {"reason": "", "evidence": self.LISTENER}) for i in range(7)}
        issues = [finding(title=f"T{i}", severity="high" if i < 6 else "medium",
                          category=["correctness", "security", "scalability", "clarity", "edge-cases"][i % 5]) for i in range(7)]
        report = self.review(*issues, **rows)
        text = verdict_summary(report, 0, 0)
        self.assertIn("dismissed 6 serious finding(s)", text)
        self.assertEqual((text.count("· **T"), "**T6**" in text), (5, False))
        self.assertIn("(high). Line: a\\.ts:2", text)
        self.assertTrue(text.endswith("- 1 more in the summary of the run.\n"), text)
        self.assertNotIn("dismissed", verdict_summary(self.review(issues[6], **rows), 0, 0))


class DisprovedOnThePullRequestTests(TestCase):
    """The same, from the command to what is sent to GitHub."""
    run_cli = test_notice.NoticeTests.run_cli
    ENTRY = {"filename": "x.py", "additions": 2, "deletions": 1,
             "patch": "@@ -1,2 +1,3 @@\n-debug = False\n+test = True\n+assert not production()\n run()"}

    def second(self, row):
        def provider(model, system, data, timeout):
            if model.id == "main":
                return answer(findings=[finding("x.py", 1, "test = True", severity="critical", title="Test mode in production",
                                                detail="Every request runs in test mode.")])
            [candidate] = json.loads(data)["candidates"]
            return Reply(json.dumps({"confirmed": [], "refuted": [{"id": candidate["id"], **row}] if row else []}), 5, 5)
        return self.run_cli(files=[self.ENTRY], reply=provider, **test_notice.SECOND)

    def test_a_disproved_finding_is_approved_and_told(self):
        code, report, [review], notices = self.second({"reason": "Produção é recusada antes.", "evidence": {
            "path": "x.py", "side": "RIGHT", "line": 2, "quote": "assert not production()"}})
        self.assertEqual((code, review["event"], review["commit_id"], review["comments"], notices), (0, "APPROVE", HEAD, [], []))
        self.assertIn("descartou 1 achado(s) grave(s)", review["body"])
        self.assertIn("- x\\.py:1 · **Test mode in production** (critical): Produção é recusada antes\\. "
                      "Linha: x\\.py:2 · assert not production\\(\\)", review["body"])
        self.assertEqual(report["verification"]["unresolved_ids"], [])

    def test_a_disproof_nobody_can_check_still_needs_a_person(self):
        for quote in ("assert production()", "debug = False"):
            code, _, reviews, [(_, _, body)] = self.second({"reason": "No.", "evidence": {
                "path": "x.py", "side": "RIGHT", "line": 2, "quote": quote}})
            self.assertEqual((code, reviews), (2, []))
            self.assertIn("1 achado(s) grave(s) sem confirmação do segundo revisor", body)
