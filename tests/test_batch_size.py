"""Larger batches: review.compact_diff names each file once, review.split_batches retries in parts what got no answer."""
from collections import Counter
from dataclasses import replace
import json
import threading
import time
from unittest import TestCase
from unittest.mock import patch

from codemurphy.config import ConfigError, load_config
from codemurphy.diff import Line, halves, make_batches, parse_patch
from codemurphy.http import RequestError, json_request
from codemurphy.providers import EMPTY_RESPONSE_ERROR, ModelError, Reply, call
from codemurphy.render import markdown
from codemurphy.review import _diff, run_review
from codemurphy.telemetry import MODEL_EVENT, review_events

from test_review_stages import added, answer, config, finding

EDIT = parse_patch("src/a.ts", "@@ -4,4 +4,5 @@ function a() {\n const x = 1;\n-old(x);\n+first(x);\n+\n+second(\"x\");\n done();")


def rows_of(data):
    """(path, side, line, text) of each changed line of a request, whatever its format."""
    data = data.get("input", data)
    for entry in data["diff"]:
        if isinstance(entry, dict):
            yield from ((entry["path"], "LEFT" if row[1] == "-" else "RIGHT", row[0], row[2])
                        for row in entry["rows"] if row[1] != " ")
        elif entry[3] != " ":
            yield entry[0], entry[1], entry[2], entry[4]


class CompactDiffTests(TestCase):
    def sent(self, files=(EDIT, added("b.ts", "b();")), **options):
        requests = []

        def provider(model, system, data, timeout, **_):
            requests.append((model.id, system, json.loads(data)))
            if model.id == "check":
                return answer(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in requests[-1][2]["candidates"]])
            extra = {"anchor_id": "D3", "before_behavior": "It ran once."} if options.get("anchored_evidence") else {}
            return answer(findings=[finding("src/a.ts", 7, 'second("x");', trigger="t", impact="i", verification="v", **extra)])
        report = run_review(config(**options), files, provider=provider)
        return requests, report

    def test_each_file_is_named_once_and_findings_still_land(self):
        requests, report = self.sent(compact_diff=True)
        self.assertEqual(requests[0][2]["diff"], [
            {"path": "src/a.ts", "rows": [[4, " ", "const x = 1;"], [5, "-", "old(x);"], [5, "+", "first(x);"], [6, "+", ""],
                                          [7, "+", 'second("x");'], [8, " ", "done();"]]},
            {"path": "b.ts", "rows": [[1, "+", "b();"]]}])
        for _, system, _ in requests:
            self.assertIn("ows are [line, kind, text] under the path of their file", system)
            self.assertNotIn("[path, side", system)
        self.assertEqual([(x["path"], x["line"]) for x in report["findings"]], [("src/a.ts", 7)])

    def test_anchors_mark_only_the_lines_that_can_hold_a_finding(self):
        requests, report = self.sent(compact_diff=True, structured_comments=True, anchored_evidence=True)
        self.assertEqual(requests[0][2]["diff"][0]["rows"], [
            [4, " ", "const x = 1;"], [5, "-", "old(x);", "D1"], [5, "+", "first(x);", "D2"], [6, "+", ""],
            [7, "+", 'second("x");', "D3"], [8, " ", "done();"]])
        self.assertIn("[line, kind, text, anchor_id] under the path of their file", requests[0][1])
        self.assertEqual([x["line"] for x in report["findings"]], [7])

    def test_off_every_row_names_its_file(self):
        for options, row in (({}, ["src/a.ts", "LEFT", 5, "-", "old(x);"]),
                             ({"structured_comments": True, "anchored_evidence": True},
                              ["src/a.ts", "LEFT", 5, "-", "old(x);", "D1"])):
            requests, _ = self.sent(**options)
            self.assertEqual(requests[0][2]["diff"][1], row)
            self.assertIn("[path, side, line, kind, text", requests[0][1])

    def test_batches_hold_more_lines_and_respect_both_budgets(self):
        files = [added(f"src/some/long/folder/file{n}.ts", *(f"call({n}, {i});" for i in range(120))) for n in range(5)]
        counts = {}
        for name in ("plain", "compact"):
            for anchored in (False, True):
                cfg = load_config({"review": {"chunk_chars": 2000, "max_diff_chars": 24_000, "max_batches": 32,
                                              "compact_diff": name == "compact", "structured_comments": anchored,
                                              "anchored_evidence": anchored}})
                batches, coverage = make_batches(files, cfg)
                sizes = [len(json.dumps(_diff(batch, cfg, {(x.path, x.side, x.number): f"D{i}" for i, x in enumerate(batch, 1)}),
                                        separators=(",", ":"))) for batch in batches]
                self.assertLessEqual(max(sizes), 2000)
                self.assertLessEqual(sum(sizes), 24_000)
                counts[name, anchored] = coverage["reviewed_lines"], len(batches)
        self.assertEqual(counts["compact", False][0], 600)
        for anchored in (False, True):
            self.assertGreater(counts["compact", anchored][0], 1.5 * counts["plain", anchored][0])


class GrowingBatchTests(TestCase):
    """Batches only grow for a change that does not fit in max_batches of the configured size."""

    def make(self, lines, *, max_diff_chars=60_000, max_batches=8, **review):
        files = [added(f"src/file{n}.ts", *(f"const value_{i} = compute({n}, {i});" for i in range(lines // 4))) for n in range(4)]
        cfg = load_config({"review": {"chunk_chars": 3000, "max_batches": max_batches, "max_diff_chars": max_diff_chars,
                                      "compact_diff": True, **review}})
        batches, coverage = make_batches(files, cfg)
        sizes = [len(json.dumps(_diff(batch, cfg, {}), separators=(",", ":"))) for batch in batches]
        return coverage, sizes

    def test_a_change_that_fits_keeps_the_configured_size(self):
        coverage, sizes = self.make(400)
        self.assertFalse(coverage["partial"])
        self.assertNotIn("batch_chars", coverage)
        self.assertLessEqual(max(sizes), 3000)

    def test_a_larger_one_grows_only_as_much_as_it_needs(self):
        before, _ = self.make(800, max_diff_chars=24_000)
        self.assertEqual((before["partial"], before["batches"], "batch_chars" in before), (True, 8, False))
        for grouped in (False, True):
            coverage, sizes = self.make(800, group_files=grouped)
            self.assertEqual((coverage["partial"], coverage["reviewed_lines"], coverage["batch_chars"]), (False, 800, 4687))
            self.assertTrue(3000 < max(sizes) <= 4687, sizes)
            self.assertLessEqual(coverage["batches"], 8)

    def test_a_change_above_the_total_budget_stays_as_it_was(self):
        coverage, sizes = self.make(2400)
        self.assertEqual((coverage["partial"], coverage["batches"], "batch_chars" in coverage), (True, 8, False))
        self.assertLessEqual(max(sizes), 3000)

    def test_the_summary_says_it(self):
        cfg = config(two=False, chunk_chars=300, max_batches=2, max_diff_chars=4000)
        files = [added("a.ts", *(f"call({n});" for n in range(40)))]
        text = markdown(run_review(cfg, files, provider=lambda *_: answer(findings=[])))
        self.assertRegex(text, r"did not fit in batches of the configured size, so each one had up to \d+ characters")
        self.assertNotIn("did not fit", markdown(run_review(replace(cfg, chunk_chars=2000), files,
                                                            provider=lambda *_: answer(findings=[]))))


class HalvesTests(TestCase):
    cfg = load_config()

    def cut(self, *files):
        batch = tuple(line for file in files for line in file.lines)
        parts = halves(batch, self.cfg)
        if parts:
            self.assertEqual(parts[0] + parts[1], batch)
            self.assertTrue(all(any(line.changed for line in part) for part in parts))
        return parts and len(parts[0])

    def test_the_cut_goes_where_reading_is_easiest(self):
        self.assertEqual(self.cut(added("a.ts", *"abcd"), added("b.ts", *"efghij")), 4)
        self.assertEqual(self.cut(parse_patch("a.ts", "@@ -1,3 +1,7 @@\n+a\n+b\n+c\n x\n+d\n+e\n y\n z")), 4)
        self.assertEqual(self.cut(added("a.ts", "a", "b", "c", "", "d", "e", "f")), 4)
        # A line stays with its replacement, even in the exact middle.
        self.assertIn(self.cut(parse_patch("a.ts", "@@ -1,3 +1,3 @@\n-a\n-b\n-c\n+d\n+e\n+f")), (2, 4))

    def test_a_far_file_boundary_does_not_win(self):
        self.assertIn(self.cut(added("a.ts", "a"), added("b.ts", *"bcdefghijklmnopqrst")), range(8, 13))

    def test_one_changed_line_cannot_be_split(self):
        self.assertIsNone(self.cut(parse_patch("a.ts", "@@ -1,2 +1,3 @@\n a\n+b\n c")))
        self.assertIsNone(halves((), self.cfg))
        self.assertEqual(self.cut(parse_patch("a.ts", "@@ -1,2 +1,4 @@\n a\n+b\n+c\n d")), 2)


class SplitTests(TestCase):
    """A provider that has no answer for more than `limit` changed lines."""

    def review(self, limit, *, lines=40, error=None, files=None, parallel=4, bug=17, poison="never", **options):
        self.calls, self.active, self.peak, lock = [], 0, 0, threading.Lock()

        def provider(model, system, data, timeout, **_):
            data = json.loads(data)
            changed = list(rows_of(data))
            with lock:
                self.calls.append((model.id, len(changed), data))
                self.active += 1
                self.peak = max(self.peak, self.active)
            time.sleep(.002)
            with lock:
                self.active -= 1
            if len(changed) > limit or any(poison in row[3] for row in changed):
                raise error or ModelError(EMPTY_RESPONSE_ERROR, too_much=True)
            if model.id == "check":
                return answer(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in data["candidates"]])
            return answer(findings=[finding(path, line, text) for path, side, line, text in changed if line == bug])
        options = {"split_batches": True, "max_parallel": parallel, "chunk_chars": 6000, "max_batches": 32, **options}
        files = files or [added("a.ts", *(f"call({n});" for n in range(1, lines + 1)))]
        return run_review(config(**options), files, provider=provider)

    def test_the_parts_cover_the_batch_and_the_report_counts_one(self):
        report = self.review(12)
        stats = report["models"]["main"]
        self.assertEqual([size for model, size, _ in self.calls if model == "main"][0], 40)
        parts = [list(rows_of(data)) for model, size, data in self.calls if model == "main" and size <= 12]
        self.assertEqual(Counter(row for part in parts for row in part),
                         Counter(("a.ts", "RIGHT", n, f"call({n});") for n in range(1, 41)))
        self.assertEqual((stats["requests"], stats["failed_requests"], stats["split_batches"], stats["extra_requests"],
                          stats["errors"]), (1, 0, 1, 6, []))
        self.assertEqual((len(stats["latencies_ms"]), report["coverage"]["batches"], report["coverage"]["partial"]),
                         (7, 1, False))
        self.assertEqual([x["line"] for x in report["findings"]], [17])
        # The verifier gets the part with the finding, not the batch that was too much.
        [(_, size, _)] = [x for x in self.calls if x[0] == "check"]
        self.assertLessEqual(size, 12)
        [trace] = report["context_trace"]
        self.assertEqual((trace["reviewers"], trace["parts"], trace["verifier"]["status"]),
                         ({"main": "completed"}, {"main": 4}, "completed"))
        self.assertIn("main: 1 batch(es) got no answer as a whole", markdown(report))
        event = next(x["properties"] for x in review_events(report, command="review", exit_code=0, duration_ms=1, environ={})
                     if x["event"] == MODEL_EVENT and x["properties"]["reviewer"] == "main")
        self.assertEqual((event["split_batches"], event["extra_requests"]), (1, 6))

    def test_a_part_without_an_answer_fails_the_batch_and_keeps_the_rest(self):
        report = self.review(12, poison="call(35)")
        stats = report["models"]["main"]
        self.assertEqual((stats["requests"], stats["failed_requests"], stats["errors"]), (1, 1, [EMPTY_RESPONSE_ERROR]))
        self.assertEqual([x["line"] for x in report["candidates"]["main"]], [17])
        self.assertEqual(report["context_trace"][0]["reviewers"], {"main": "failed"})

    def test_a_batch_costs_seven_requests_at_most(self):
        self.review(0, lines=100)
        self.assertEqual(len(self.calls), 7)

    def test_only_an_answer_that_was_too_much_is_split(self):
        for error in (ModelError("HTTP 500"), ModelError("Model refused or filtered the response"), ModelError("HTTP 400", status=400)):
            with self.subTest(error=str(error)):
                self.assertEqual(self.review(12, error=error)["models"]["main"]["failed_requests"], 1)
                self.assertEqual(len(self.calls), 1)
        report = self.review(12, split_batches=False)
        self.assertEqual((len(self.calls), report["models"]["main"]["failed_requests"]), (1, 1))
        self.assertNotIn("split_batches", report["models"]["main"])

    def test_every_batch_can_split_at_once_without_running_out_of_threads(self):
        files = [added(f"f{n}.ts", *(f"call({n}, {i}, 'some text');" for i in range(1, 41))) for n in range(12)]
        for parallel in (1, 2, 5):
            with self.subTest(parallel=parallel):
                report = self.review(12, files=files, parallel=parallel, chunk_chars=1400, max_diff_chars=60_000, two=False)
                stats = report["models"]["main"]
                self.assertEqual((stats["requests"], stats["failed_requests"]), (report["coverage"]["batches"], 0))
                self.assertGreater(stats["split_batches"], 10)
                self.assertLessEqual(self.peak, parallel)
                self.assertEqual({(x["path"], x["line"]) for x in report["findings"]}, {(f"f{n}.ts", 17) for n in range(12)})

    def test_the_second_round_and_anchors_use_the_parts(self):
        report = self.review(12, large_changes={"min_lines": 1, "plan": False, "second_round": True})
        self.assertEqual(report["second_round"]["requests"], 4)
        self.assertEqual(report["context_trace"][0]["second_round"]["status"], "completed")
        seen = []

        def provider(model, system, data, timeout, **_):
            rows = json.loads(data)["diff"]
            if len(rows) > 12:
                raise ModelError("x", too_much=True)
            seen.append([row[5] for row in rows])
            return answer(findings=[])
        cfg = config(two=False, structured_comments=True, anchored_evidence=True, split_batches=True)
        run_review(cfg, [added("a.ts", *(f"c({n});" for n in range(10, 50)))], provider=provider)
        self.assertEqual(sorted(seen), [[f"D{n}" for n in range(1, 11)]] * 4)

    def test_a_verification_that_is_too_much_is_split_by_finding(self):
        for policy in ("confirm", "refute"):
            sizes = []

            def provider(model, system, data, timeout, **_):
                data = json.loads(data)
                if model.id == "main":
                    return answer(findings=[finding("a.ts", n, f"call({n});") for n in range(1, 6)])
                sizes.append(len(data["candidates"]))
                if len(data["candidates"]) > 2:
                    raise ModelError(EMPTY_RESPONSE_ERROR, too_much=True)
                if policy == "confirm":
                    return answer(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in data["candidates"]])
                return answer(verdicts=[{"id": x["id"], "verdict": "refuted", "reason": "r", "evidence": {
                    "path": "a.ts", "line": 9, "quote": "call(9);"}} for x in data["candidates"]])
            files = [added("a.ts", *(f"call({n});" for n in range(1, 10)))]
            report = run_review(config(verify_policy=policy, split_batches=True), files, provider=provider)
            found = report["verification"]
            self.assertEqual((found["failed_requests"], found["checked"], found["split_batches"], sorted(sizes)),
                             (0, 5, 1, [1, 2, 2, 3, 5]))
            self.assertEqual((len(report["findings"]), len(found.get("refuted", ()))), (5, 0) if policy == "confirm" else (0, 5))


class SignalTests(TestCase):
    """Which failures say that the request was too much."""

    def test_provider_failures(self):
        [model] = load_config({"models": [{"id": "m", "model": "x", "api_key_env": None}]}).models
        for error, too_much in ((RequestError("HTTP 500", 500, "empty_response"), True), (RequestError("HTTP 413", 413), True),
                                (RequestError("HTTP 504", 504), True), (RequestError("Network or TLS error", reason="timeout"), True),
                                (RequestError("Network or TLS error"), False), (RequestError("HTTP 500", 500), False),
                                (RequestError("HTTP 429", 429), False)):
            with self.subTest(error=str(error), reason=error.reason), \
                    patch("codemurphy.providers.json_request", side_effect=error), self.assertRaises(ModelError) as caught:
                call(model, "s", "{}", 5)
            self.assertEqual(caught.exception.too_much, too_much)

    def test_a_server_that_never_answers_is_a_timeout_and_a_closed_port_is_not(self):
        import socket
        with socket.create_server(("127.0.0.1", 0)) as server:
            url = f"http://127.0.0.1:{server.getsockname()[1]}"
            with self.assertRaises(RequestError) as caught:
                json_request(url, method="POST", body={}, timeout=.05)
            self.assertEqual((caught.exception.reason, str(caught.exception)), ("timeout", "Network or TLS error"))
        with self.assertRaises(RequestError) as caught:
            json_request(url, method="POST", body={}, timeout=.05)
        self.assertIsNone(caught.exception.reason)

    def test_answers_cut_or_empty(self):
        files = [added("a.ts", *(f"call({n});" for n in range(8)))]
        for reply, calls in ((Reply("", 1, 1, stop_reason="output_limit"), 7), (Reply("  ", 1, 1), 7),
                             (Reply("Sorry, no.", 1, 1), 1), (Reply("", 1, 1, stop_reason="refused"), 1)):
            sent = []
            with self.subTest(reply=reply):
                run_review(config(two=False, split_batches=True), files, provider=lambda *_, **__: sent.append(1) or reply)
                self.assertEqual(len(sent), calls)

    def test_options_are_booleans(self):
        for key in ("compact_diff", "split_batches"):
            with self.assertRaisesRegex(ConfigError, key):
                load_config({"review": {key: 1}})


class LineTests(TestCase):
    def test_the_kind_gives_the_side(self):
        for line in EDIT.lines:
            self.assertEqual(line.side, "LEFT" if line.kind == "-" else "RIGHT")
        self.assertEqual(Line("a", "LEFT", 3, "-", "x").row(compact=True), [3, "-", "x"])
