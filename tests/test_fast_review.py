"""Limits that keep a review fast and stop it from running again and again on the same PR."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
import tempfile
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from codemurphy.cli import main
from codemurphy.config import ConfigError, load_config
from codemurphy.diff import parse_patch
from codemurphy.github import reviews_since, snapshot
from codemurphy.providers import ModelError, Reply
from codemurphy.render import markdown
from codemurphy.review import DEADLINE_ERROR, config_fingerprint, run_review

from test_github import BASE, HEAD, PREFIX, REPO, FakeGitHub, pull

BOT = "github-actions[bot]"
REVIEWS = PREFIX + "/reviews?per_page=100&page=1"
COMMENTS = PREFIX + "/comments?per_page=100&page=1"
FILES = PREFIX + "/files?per_page=100&page=1"
MODEL = {"id": "m", "model": "fixture", "api_key_env": None}


def stamp(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def review(minutes_ago, login=BOT, head=HEAD):
    return {"user": {"login": login}, "state": "COMMENTED", "commit_id": head, "submitted_at": stamp(minutes_ago),
            "body": f"summary\n<!-- codemurphy:{BASE}:{head} -->"}


def entry(path="x.py", lines=1):
    body = "".join(f"+value_{i} = {i}\n" for i in range(lines))
    return {"filename": path, "additions": lines, "deletions": 0, "patch": f"@@ -0,0 +1,{lines} @@\n{body}"}


class ConfigTests(TestCase):
    def test_defaults_change_nothing(self):
        cfg = load_config({})
        self.assertEqual((cfg.deadline, cfg.max_changed_lines, cfg.skip_bots, cfg.skip_label,
                          cfg.max_reviews_per_hour), (0, 0, False, "", 0))

    def test_values_are_read_and_bounded(self):
        cfg = load_config({"review": {"deadline": 90, "max_changed_lines": 1500, "skip_bots": True,
                                      "skip_label": "skip-codemurphy", "max_reviews_per_hour": 3}})
        self.assertEqual((cfg.deadline, cfg.max_changed_lines, cfg.skip_bots, cfg.skip_label,
                          cfg.max_reviews_per_hour), (90, 1500, True, "skip-codemurphy", 3))
        for review in ({"deadline": 1801}, {"deadline": -1}, {"max_reviews_per_hour": 101},
                       {"max_changed_lines": -5}, {"skip_bots": "yes"}, {"skip_label": 7},
                       {"skip_label": "x" * 51}):
            with self.subTest(review=review), self.assertRaises(ConfigError):
                load_config({"review": review})

    def test_gating_options_do_not_change_the_review_fingerprint(self):
        plain = config_fingerprint(load_config({"models": [MODEL]}))
        gated = config_fingerprint(load_config({"models": [MODEL], "review": {
            "max_changed_lines": 10, "skip_bots": True, "skip_label": "x", "max_reviews_per_hour": 1}}))
        self.assertEqual(plain, gated)
        self.assertNotEqual(plain, config_fingerprint(load_config({"models": [MODEL], "review": {"deadline": 60}})))


class DeadlineTests(TestCase):
    FILES = [parse_patch("a.py", "@@ -0,0 +1 @@\n+a = 1")]

    def test_verification_can_start_while_a_comparison_reviewer_is_busy(self):
        models = [{"id": "shadow", "model": "slow"}, MODEL, {"id": "critic", "model": "verifier"}]
        cfg = load_config({"models": models, "primary": "m", "review": {"verify_with": "critic", "max_parallel": 3}})
        verifying = Event()

        def provider(model, system, data, timeout):
            payload = json.loads(data)
            if "candidates" in payload:
                verifying.set()
                [candidate] = payload["candidates"]
                return Reply(json.dumps({"confirmed": [{"id": candidate["id"], "quote": "a = 1"}]}), 5, 3)
            if model.id == "shadow":
                self.assertTrue(verifying.wait(timeout=2), "Verification waited for the shadow reviewer")
            if model.id == "m":
                finding = {"path": "a.py", "side": "RIGHT", "line": 1, "quote": "a = 1",
                           "title": "Wrong initial value", "detail": "First item gets index 1.",
                           "category": "correctness", "severity": "medium", "confidence": .9,
                           "suggestion": "Start at zero."}
                return Reply(json.dumps({"findings": [finding]}), 5, 10)
            return Reply('{"findings": []}', 5, 1)

        report = run_review(cfg, self.FILES, mode="compare", provider=provider)
        self.assertEqual(report["verification"]["confirmed"], 1)
        self.assertEqual(list(report["models"]), ["shadow", "m", "critic"])
        self.assertEqual(list(report["candidates"]), ["static", "shadow", "m", "critic"])
        self.assertEqual(report["context_trace"][0]["reviewers"]["shadow"], "completed")

    def test_request_timeout_is_capped_by_the_time_left(self):
        seen = []
        def provider(model, system, data, timeout):
            seen.append(timeout)
            return Reply('{"findings": []}', 1, 1)
        cfg = load_config({"models": [MODEL], "review": {"timeout": 120, "deadline": 30}})
        report = run_review(cfg, self.FILES, provider=provider)
        self.assertEqual(report["models"]["m"]["failed_requests"], 0)
        self.assertTrue(seen and all(t <= 30 for t in seen), seen)

    def test_no_request_starts_once_the_deadline_is_spent(self):
        calls = []
        def provider(model, system, data, timeout):
            calls.append(timeout)
            return Reply('{"findings": []}', 1, 1)
        cfg = load_config({"models": [MODEL], "review": {"deadline": 30}})
        clock = iter([1000.0] + [1027.0] * 50)
        with patch("codemurphy.review.time.perf_counter", side_effect=lambda: next(clock)):
            report = run_review(cfg, self.FILES, provider=provider)
        self.assertEqual(calls, [])
        self.assertEqual(report["models"]["m"]["errors"], [DEADLINE_ERROR])

    def test_without_a_deadline_the_configured_timeout_applies(self):
        seen = []
        def provider(model, system, data, timeout):
            seen.append(timeout)
            return Reply('{"findings": []}', 1, 1)
        run_review(load_config({"models": [MODEL], "review": {"timeout": 42}}), self.FILES, provider=provider)
        self.assertEqual(set(seen), {42})


class PullMetadataTests(TestCase):
    def pr(self, **user):
        data = pull()
        data["user"] = user or {"login": "contributor", "type": "User"}
        data["labels"] = [{"name": "Skip-CodeMurphy"}, {"bad": 1}]
        data["changed_files"] = 2
        return snapshot(FakeGitHub({PREFIX: data, FILES: [entry("x.py", 3), entry("y.py", 4)]}), REPO, 5)

    def test_author_labels_and_size_are_read(self):
        pr = self.pr()
        self.assertEqual((pr.author, pr.author_is_bot, pr.labels, pr.changed_lines),
                         ("contributor", False, ("Skip-CodeMurphy",), 7))

    def test_bots_are_recognized_by_type_or_login(self):
        self.assertTrue(self.pr(login="dependabot[bot]", type="Bot").author_is_bot)
        self.assertTrue(self.pr(login="renovate[bot]").author_is_bot)


class ReviewsSinceTests(TestCase):
    def setUp(self):
        self.pr = snapshot(FakeGitHub({PREFIX: pull(), FILES: [entry()]}), REPO, 5)

    def test_counts_only_recent_marked_reviews_by_the_publisher(self):
        unmarked = review(5)
        unmarked["body"] = "plain review"
        api = FakeGitHub({REVIEWS: [review(5), review(30), review(90), review(5, login="someone"), unmarked]})
        self.assertEqual(reviews_since(api, self.pr, BOT, stamp(60)), 2)


class CliGateTests(TestCase):
    def run_cli(self, api, review_config, *flags, static=True):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"models": [] if static else [MODEL], "review": review_config}, handle)
            output, error = StringIO(), StringIO()
            with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture"}), \
                 patch("codemurphy.cli.GitHub", return_value=api), redirect_stdout(output), redirect_stderr(error):
                code = main(["github", "--repo", REPO, "--pr", "5", "--format", "json", "--config", path,
                             "--publisher-login", BOT, *(["--static-only"] if static else []), *flags])
        return code, output.getvalue(), error.getvalue()

    def fixture(self, reviews=(), lines=1, **user):
        data = pull()
        if user:
            data["user"] = user
        data["labels"] = [{"name": "skip-codemurphy"}]
        return FakeGitHub({PREFIX: data, FILES: [entry("x.py", lines)], REVIEWS: list(reviews), COMMENTS: []})

    def test_bot_prs_are_skipped_without_posting(self):
        api = self.fixture(login="dependabot[bot]", type="Bot")
        code, out, _ = self.run_cli(api, {"skip_bots": True}, "--publish")
        self.assertEqual(code, 0)
        self.assertIn("bot account", json.loads(out)["skipped"])
        self.assertTrue(all(body is None for _, body in api.calls))

    def test_human_prs_are_reviewed_when_skip_bots_is_on(self):
        _, out, _ = self.run_cli(self.fixture(), {"skip_bots": True})
        self.assertNotIn("skipped", json.loads(out))

    def test_skip_label_matches_without_case(self):
        _, out, _ = self.run_cli(self.fixture(), {"skip_label": "Skip-CodeMurphy"})
        self.assertIn("label", json.loads(out)["skipped"])

    def test_hourly_cap_stops_repeat_reviews(self):
        api = self.fixture([review(10, head="d" * 40), review(20, head="e" * 40)])
        code, out, _ = self.run_cli(api, {"max_reviews_per_hour": 2}, "--publish")
        self.assertEqual(code, 0)
        self.assertIn("2 review(s) in the last hour", json.loads(out)["skipped"])
        [(path, body)] = [call for call in api.calls if call[1] is not None]
        self.assertEqual(path, f"/repos/{REPO}/issues/5/comments")
        self.assertIn("in the last hour", body["body"])

    def test_hourly_cap_lets_the_review_through_below_the_limit(self):
        api = self.fixture([review(10, head="d" * 40), review(80, head="e" * 40)])
        _, out, _ = self.run_cli(api, {"max_reviews_per_hour": 2}, "--publish")
        self.assertNotIn("skipped", json.loads(out))
        self.assertTrue(any(body is not None for _, body in api.calls))

    def test_large_prs_get_the_deterministic_check_only(self):
        with patch("codemurphy.providers.call", side_effect=AssertionError("model called")):
            code, out, _ = self.run_cli(self.fixture(lines=40), {"max_changed_lines": 25}, static=False)
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["limited"], {"changed_lines": 40, "max_changed_lines": 25})
        self.assertEqual(report["mode"], "static")
        self.assertIn("review.max_changed_lines (25): models were not called", markdown(report))

    def test_excluded_files_do_not_count_towards_the_line_limit(self):
        api = self.fixture()
        api.responses[PREFIX]["changed_files"] = 2
        api.responses[FILES] = [entry("x.py", 5), entry("app.lock", 9000)]
        config = {"max_changed_lines": 25, "exclude": ["**/*.lock"]}
        with patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(
                *a, provider=lambda *x: Reply('{"findings": []}', 1, 1), **k)):
            _, out, _ = self.run_cli(api, config, static=False)
        report = json.loads(out)
        self.assertNotIn("limited", report)
        self.assertEqual(report["models"]["m"]["requests"], 1)


class RetryTests(TestCase):
    FILES = [parse_patch("a.py", "@@ -0,0 +1 @@\n+a = 1")]

    def provider(self, *outcomes):
        calls = []
        def provider(model, system, data, timeout):
            calls.append(timeout)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return Reply('{"findings": []}', 1, 1)
        return provider, calls

    def run_with(self, provider, review=None):
        cfg = load_config({"models": [MODEL], "review": review or {}})
        with patch("codemurphy.review.time.sleep") as sleep:
            report = run_review(cfg, self.FILES, provider=provider)
        return report["models"]["m"], sleep

    def test_a_provider_failure_is_retried_once(self):
        provider, calls = self.provider(ModelError("HTTP 500", retryable=True), "ok")
        stats, sleep = self.run_with(provider)
        self.assertEqual((len(calls), stats["failed_requests"], stats["errors"]), (2, 0, []))
        sleep.assert_called_once()

    def test_a_second_failure_is_reported_with_the_retry(self):
        provider, calls = self.provider(*[ModelError("HTTP 503", retryable=True)] * 2)
        stats, _ = self.run_with(provider)
        self.assertEqual(len(calls), 2)
        self.assertEqual(stats["errors"], ["HTTP 503 (after a retry)"])

    def test_a_rate_limit_is_waited_out_for_longer_each_time(self):
        limit = ModelError("HTTP 429", retryable=True, status=429)
        provider, calls = self.provider(*[limit] * 5, "ok")
        with patch("codemurphy.review.uniform", return_value=1):
            stats, sleep = self.run_with(provider)
        self.assertEqual((len(calls), stats["failed_requests"]), (6, 0))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 5, 10, 20, 30])
        provider, calls = self.provider(*[limit] * 7)
        stats, _ = self.run_with(provider)
        self.assertEqual((len(calls), stats["errors"]), (6, ["HTTP 429 (after 5 retries)"]))

    def test_the_wait_the_provider_asks_for(self):
        def outcome(seconds):
            provider, calls = self.provider(
                ModelError("HTTP 429", retryable=True, status=429, retry_after=seconds), "ok")
            with patch("codemurphy.review.uniform", return_value=1):
                stats, sleep = self.run_with(provider)
            return [call.args[0] for call in sleep.call_args_list], stats["errors"]
        self.assertEqual(outcome(12), ([12], []))
        self.assertEqual(outcome(0), ([2], []))
        self.assertEqual(outcome(3600), ([], ["HTTP 429"]))

    def test_a_rate_limit_does_not_use_up_the_retry_of_an_outage(self):
        provider, calls = self.provider(ModelError("HTTP 429", retryable=True, status=429),
                                        ModelError("HTTP 500", retryable=True, status=500), "ok")
        stats, _ = self.run_with(provider)
        self.assertEqual((len(calls), stats["errors"]), (3, []))

    def test_client_errors_are_not_retried(self):
        provider, calls = self.provider(ModelError("HTTP 400"), "ok")
        stats, _ = self.run_with(provider)
        self.assertEqual((len(calls), stats["errors"]), (1, ["HTTP 400"]))

    def test_no_retry_without_time_left_before_the_deadline(self):
        provider, calls = self.provider(ModelError("HTTP 500", retryable=True), "ok")
        cfg = load_config({"models": [MODEL], "review": {"deadline": 30}})
        clock = iter([1000.0, 1000.0, 1000.0, 1026.0] + [1026.0] * 50)
        with patch("codemurphy.review.time.perf_counter", side_effect=lambda: next(clock)), \
             patch("codemurphy.review.time.sleep"):
            stats = run_review(cfg, self.FILES, provider=provider)["models"]["m"]
        self.assertEqual((len(calls), stats["errors"]), (1, ["HTTP 500"]))

    def test_http_status_decides_what_is_retryable(self):
        from codemurphy.http import RequestError
        from codemurphy.providers import call
        model = load_config({"models": [MODEL]}).models[0]
        for status, retryable in ((500, True), (429, True), (502, True), (400, False), (401, False), (None, False)):
            with self.subTest(status=status), \
                 patch("codemurphy.providers.json_request", side_effect=RequestError("x", status)), \
                 self.assertRaises(ModelError) as caught:
                call(model, "s", "{}", 5)
            self.assertIs(caught.exception.retryable, retryable)


class EmptyResponseTests(TestCase):
    def serve(self, status, body, **headers):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_marker_is_recognized_without_exposing_the_body(self):
        from codemurphy.http import RequestError, json_request
        url = self.serve(500, b'{"error":"empty response content","secret":"do-not-leak"}')
        with self.assertRaises(RequestError) as caught:
            json_request(url, method="POST", body={})
        self.assertEqual((caught.exception.status, caught.exception.reason, str(caught.exception)),
                         (500, "empty_response", "HTTP 500"))

    def test_other_errors_have_no_reason(self):
        from codemurphy.http import RequestError, json_request
        with self.assertRaises(RequestError) as caught:
            json_request(self.serve(500, b'{"error":"upstream"}'), method="POST", body={})
        self.assertIsNone(caught.exception.reason)

    def test_the_requested_wait_reaches_the_review(self):
        from codemurphy.providers import call
        cfg = load_config({"models": [{"id": "m", "model": "fixture", "api_key_env": None, "base_url": "http://127.0.0.1"}]})
        for header, expected in (("7", 7), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-1", None)):
            url = self.serve(429, b'{"error":"slow down"}', Retry_After=header)
            with self.subTest(header=header), self.assertRaises(ModelError) as caught:
                call(replace(cfg.models[0], base_url=url), "s", "{}", 5)
            self.assertEqual((caught.exception.status, caught.exception.retry_after), (429, expected))

    def test_empty_response_is_reported_and_not_retried(self):
        from codemurphy.providers import EMPTY_RESPONSE_ERROR, call
        url = self.serve(500, b'{"error":"empty response content"}')
        cfg = load_config({"models": [{"id": "m", "model": "fixture", "api_key_env": None, "base_url": url}]})
        calls = []
        def provider(*args, **kwargs):
            calls.append(1)
            return call(*args, **kwargs)
        with patch("codemurphy.review.time.sleep") as sleep:
            stats = run_review(cfg, [parse_patch("a.py", "@@ -0,0 +1 @@\n+a = 1")], provider=provider)["models"]["m"]
        self.assertEqual((len(calls), stats["errors"]), (1, [EMPTY_RESPONSE_ERROR]))
        sleep.assert_not_called()


class OutputTokenCeilingTests(TestCase):
    def model(self, tokens):
        return load_config({"models": [dict(MODEL, max_output_tokens=tokens)]}).models[0]

    def test_reasoning_models_can_get_a_large_output_budget(self):
        self.assertEqual(self.model(64000).max_output_tokens, 64000)
        self.assertEqual(self.model(128000).max_output_tokens, 128000)

    def test_the_ceiling_still_applies(self):
        for tokens in (128001, 255):
            with self.subTest(tokens=tokens), self.assertRaises(ConfigError):
                self.model(tokens)
