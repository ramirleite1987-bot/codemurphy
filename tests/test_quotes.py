"""Quoted code against the real line, and the line a finding is about when the model miscounts."""
import json
from unittest import TestCase

from codemurphy.context import Reference
from codemurphy.diff import parse_patch
from codemurphy.quotes import NO, PART, WHOLE, Quote, distinct, is_comment
from codemurphy.review import run_review
from test_review_stages import added, answer, config, finding

LINE = '\tif (user.role !== "admin") return deny(user);'


class QuoteTests(TestCase):
    def test_a_copy_with_small_differences_is_the_line(self):
        code = LINE.strip()
        for quote in (LINE, code, code.replace(" ", "   "), "+" + LINE, "- " + code, "12| " + code, "+12 | " + code,
                      code.replace('"', '\\"'), "return x;\n" + code, "```\n" + LINE + "\n```"):
            self.assertEqual(Quote(quote).fit(LINE), WHOLE, quote)

    def test_a_fragment_is_only_a_part(self):
        for quote in ("return deny(user);", 'if (user.role !== "admin")…', "... return deny(user);", '(user.role !== "admin")'):
            self.assertEqual(Quote(quote).fit(LINE), PART, quote)
        for quote in ("return", "deny()", "user.name", "", "   ", None, 3, "...", 'if (user.role === "admin") return deny(user);'):
            self.assertEqual(Quote(quote).fit(LINE), NO, quote)

    def test_the_nearest_equal_line_is_found_and_a_tie_is_not_decided(self):
        lines = [(3, "save(row);"), (9, "  save(row);"), (12, "}"), (20, "load(row);")]
        quote = Quote("save(row);")
        self.assertEqual([quote.find(lines, number) for number in (1, 5, 6, 8, 40)], [3, 3, None, 9, 9])
        self.assertIsNone(Quote("}").find(lines, 12))
        self.assertIsNone(Quote("row").find(lines, 3))
        self.assertIsNone(Quote("").find(lines, 3))
        # Several lines are where the first one that exists is.
        self.assertEqual(Quote("}\nload(row);\nsave(row);").find(lines, 3), 20)

    def test_what_is_a_comment_and_what_says_nothing(self):
        for text in ("// x", "  # x", "#", "#!/bin/sh", "/** x", " * x", " */", "*", "-- x", "<!-- x -->", "## Title"):
            self.assertTrue(is_comment(text), text)
        for text in ("#include <a.h>", "#name {", "*ptr = 1;", "--flag", "--count;", "x = 1  # y", "a // b", "*args,"):
            self.assertFalse(is_comment(text), text)
        self.assertEqual([distinct(text) for text in ("}", "});", "fi", "end", "x = 1;", "a.b.c")],
                         [False, False, False, True, False, True])


class AnchorTests(TestCase):
    """The quote decides which changed line a finding is about."""
    files = [parse_patch("src/a.ts", "@@ -4,4 +4,5 @@\n-const old = load(id);\n+const row = load(id);\n+save(row);\n"
                                     " keep(row);\n+save(row);\n+const other = load(id);\n-}\n-drop(row);"),
             added("src/b.ts", "const only = here();", "save(row);")]

    def one(self, path, line, quote, side="RIGHT"):
        report = run_review(config(two=False), self.files,
                            provider=lambda *_: answer(findings=[finding(path, line, quote, side=side)]))
        return next(((x["path"], x["side"], x["line"]) for x in report["findings"]),
                    report["models"]["main"]["rejected_reasons"])

    def test_the_named_line_stands_when_the_quote_fits_it(self):
        self.assertEqual(self.one("src/a.ts", 7, "save(row);"), ("src/a.ts", "RIGHT", 7))
        self.assertEqual(self.one("src/a.ts", 8, "const other = load("), ("src/a.ts", "RIGHT", 8))
        self.assertEqual(self.one("src/a.ts", "8", "const other = load(id);"), ("src/a.ts", "RIGHT", 8))

    def test_a_miscounted_line_is_where_its_code_is(self):
        self.assertEqual(self.one("src/a.ts", 5, "const other = load(id);"), ("src/a.ts", "RIGHT", 8))
        self.assertEqual(self.one("src/a.ts", 99, "save(row);"), ("src/a.ts", "RIGHT", 7))
        self.assertEqual(self.one("src/a.ts", 1, "save(row);"), ("src/a.ts", "RIGHT", 5))
        self.assertEqual(self.one("src/a.ts", 4, "const old = load(id);"), ("src/a.ts", "LEFT", 4))
        self.assertEqual(self.one("src/a.ts", 2, "const only = here();"), ("src/b.ts", "RIGHT", 1))
        self.assertEqual(self.one("missing.ts", 1, "const only = here();"), ("src/b.ts", "RIGHT", 1))

    def test_what_would_be_a_guess_stays_rejected(self):
        # As far from one copy as from the other, in two files, only a fragment, or too common to be told apart.
        self.assertEqual(self.one("src/a.ts", 6, "save(row);"), {"unknown_diff_anchor": 1})
        self.assertEqual(self.one("missing.ts", 1, "save(row);"), {"unknown_diff_anchor": 1})
        self.assertEqual(self.one("src/a.ts", 5, "const other = load("), {"diff_quote_mismatch": 1})
        self.assertEqual(self.one("src/a.ts", 99, "const other = load("), {"unknown_diff_anchor": 1})
        self.assertEqual(self.one("src/a.ts", 1, "}", side="LEFT"), {"unknown_diff_anchor": 1})
        self.assertEqual(self.one("src/a.ts", None, "save(row);"), {"invalid_diff_line": 1})
        # An unchanged line is not something this change did.
        self.assertEqual(self.one("src/a.ts", 6, "keep(row);"), {"unknown_diff_anchor": 1})


class CopySlipTests(TestCase):
    files = [added("a.ts", "const a = 1;", "const b = 2;")]
    refs = [Reference("project:1", "project", "a" * 40, "rules.md", "# Rules\nEvery value is even.\n\nNever skip a check.", start_line=10)]

    def review(self, two=False, **change):
        def provider(model, system, data, timeout):
            if model.id == "main":
                return answer(findings=[finding(**change)])
            return answer(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in json.loads(data)["candidates"]])
        report = run_review(config(two=two), self.files, self.refs, provider=provider)
        return report["findings"], report["models"]["main"]

    def cite(self, line, quote, *, two=False, source="project:1"):
        issues, stats = self.review(two, citations=[{"id": source, "line": line, "quote": quote}])
        return [x["line"] for x in issues[0]["citations"]] if issues else stats["rejected_reasons"]

    def test_a_cited_line_is_found_by_its_text(self):
        self.assertEqual(self.cite(13, "Never skip a check."), [13])
        self.assertEqual(self.cite(4, "Never skip a check."), [13])
        self.assertEqual(self.cite(12, "Every value is even."), [11])

    def test_an_invented_source_costs_the_finding_only_when_nobody_checks_it(self):
        for cited in ((13, "Skip every check."), (12, "Nothing here."), (13, "Never skip a check.", "project:9")):
            line, quote, *source = cited
            options = {"source": source[0]} if source else {}
            self.assertEqual(sum(self.cite(line, quote, **options).values()), 1, cited)
            self.assertEqual(self.cite(line, quote, two=True, **options), [], cited)

    def test_a_long_text_is_cut_and_keeps_the_finding(self):
        [issue], _ = self.review(title="word " * 60, detail="d" * 3000, suggestion="Fix it. " * 400)
        self.assertTrue(issue["title"].endswith("word…"), issue["title"])
        self.assertEqual([len(issue[key]) <= size for key, size in (("title", 160), ("detail", 1600), ("suggestion", 1200))],
                         [True] * 3)

    def test_a_finding_the_project_leaves_out_needs_no_evidence(self):
        for change in ({"severity": "low"}, {"confidence": .2}):
            issues, stats = self.review(quote="invented", **change)
            self.assertEqual((issues, stats["filtered"], stats["rejected"]), ([], 1, 0))
        self.assertEqual(self.review(quote="invented")[1]["rejected_reasons"], {"diff_quote_mismatch": 1})
