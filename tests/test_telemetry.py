from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from codemurphy import posthog_dashboard, telemetry
from codemurphy.cli import main
from codemurphy.config import ConfigError, load_config
from codemurphy.diff import parse_patch
from codemurphy.http import RequestError
from codemurphy.providers import ModelError, Reply
from codemurphy.review import run_review

KEY = "phc_syntheticProjectKey123"
SECRET_LINE = "load(customer_record)  # secret business logic"
TOKEN = "ghp_" + "Zz09" * 9


def finding(**changes):
    return {"path": "billing/charge.py", "side": "RIGHT", "line": 9, "quote": SECRET_LINE,
            "category": "correctness", "severity": "high", "confidence": .94,
            "title": "Customer record is not validated", "detail": "A malformed record aborts the batch.",
            "suggestion": "Validate the customer record.", **changes}


def sample_report(**source):
    models = [{"id": "main", "model": "fake-main", "api_key_env": None,
               "input_usd_per_million": 1, "output_usd_per_million": 2},
              {"id": "shadow", "model": "fake-shadow", "api_key_env": None}]
    def provider(model, system, data, timeout):
        if model.id == "shadow":
            raise ModelError("HTTP 429")
        return Reply(json.dumps({"findings": [finding()]}), 1000, 200, "fake-main-2026")
    patch_text = f"@@ -8,1 +8,3 @@\n # prep\n+{SECRET_LINE}\n+token = '{TOKEN}'"
    report = run_review(load_config({"models": models, "primary": "main"}),
                        [parse_patch("billing/charge.py", patch_text)], mode="compare", provider=provider,
                        source={"kind": "github", "repo": "acme/payments", "pr": 42, "base": "a" * 40,
                                "head": "b" * 40, **source}, pr_text="Private PR description")
    report["review_mode"] = "comment"
    report["publication"] = "posted"
    return report


class SettingsTests(unittest.TestCase):
    def test_disabled_without_a_key_or_when_switched_off(self):
        self.assertIsNone(telemetry.settings({}))
        self.assertIsNone(telemetry.settings({telemetry.KEY_ENV: "  "}))
        for value in ("off", "false", "0", "NO"):
            self.assertIsNone(telemetry.settings({telemetry.KEY_ENV: KEY, telemetry.SWITCH_ENV: value}))

    def test_default_and_custom_hosts(self):
        self.assertEqual(telemetry.settings({telemetry.KEY_ENV: KEY}), ("https://us.i.posthog.com/batch/", KEY))
        self.assertEqual(telemetry.settings({telemetry.KEY_ENV: KEY, telemetry.HOST_ENV: "https://eu.i.posthog.com/"}),
                         ("https://eu.i.posthog.com/batch/", KEY))
        self.assertEqual(telemetry.settings({telemetry.KEY_ENV: KEY, telemetry.HOST_ENV: "http://localhost:8000"})[0],
                         "http://localhost:8000/batch/")

    def test_rejects_plain_http_and_credentials_in_host(self):
        for host in ("http://posthog.example.com", "https://user:pw@posthog.example.com", "ftp://x",
                     "https://posthog.example.com/?a=1"):
            with self.subTest(host=host):
                self.assertIsNone(telemetry.settings({telemetry.KEY_ENV: KEY, telemetry.HOST_ENV: host}))


class EventTests(unittest.TestCase):
    def setUp(self):
        self.report = sample_report()
        self.env = {"GITHUB_RUN_ID": "777", "GITHUB_EVENT_NAME": "pull_request_target", "RUNNER_OS": "Linux"}
        self.events = telemetry.review_events(self.report, command="github", exit_code=0, duration_ms=1234.5,
                                              environ=self.env, now="2026-12-11T00:00:00+00:00")

    def test_never_sends_code_paths_titles_or_credentials(self):
        wire = json.dumps(self.events)
        for private in (SECRET_LINE, "customer_record", "billing/charge.py", "charge.py", TOKEN,
                        "Customer record is not validated", "malformed record", "Private PR description"):
            self.assertNotIn(private, wire)

    def test_review_event_aggregates_timing_tokens_cost_and_findings(self):
        review, *models = self.events
        props = review["properties"]
        self.assertEqual(review["event"], telemetry.REVIEW_EVENT)
        self.assertEqual(review["distinct_id"], "repo:acme/payments")
        self.assertFalse(props["$process_person_profile"])
        self.assertEqual((props["repo"], props["pr"], props["mode"]), ("acme/payments", 42, "compare"))
        self.assertEqual(props["duration_ms"], 1234.5)
        self.assertIsInstance(props["review_wall_ms"], float)
        self.assertEqual(props["primary_model"], "fake-main")
        self.assertEqual((props["requests"], props["failed_requests"]), (2, 1))
        # The shadow failed without usage, so totals across models are unknown rather than understated.
        self.assertIsNone(props["input_tokens"])
        self.assertEqual(props["findings_total"], len(self.report["findings"]))
        self.assertEqual(props["findings_high"], 2)  # model finding + static credential
        self.assertEqual(props["static_findings"], 1)
        self.assertEqual((props["outcome"], props["publication"], props["incremental_mode"]), ("ok", "posted", "off"))
        self.assertEqual(props["github_run_id"], "777")
        self.assertEqual(len(models), 2)

    def test_model_events_carry_per_model_usage_and_errors(self):
        by_reviewer = {e["properties"]["reviewer"]: e["properties"] for e in self.events[1:]}
        main_props, shadow = by_reviewer["main"], by_reviewer["shadow"]
        self.assertEqual((main_props["role"], shadow["role"]), ("primary", "shadow"))
        self.assertEqual((main_props["input_tokens"], main_props["output_tokens"]), (1000, 200))
        self.assertEqual(main_props["estimated_usd"], .0014)
        self.assertEqual(main_props["resolved_models"], ["fake-main-2026"])
        self.assertEqual(shadow["errors"], ["HTTP 429"])
        self.assertEqual(shadow["failed_requests"], 1)

    def test_event_ids_are_stable_for_deduplication(self):
        again = telemetry.review_events(self.report, command="github", exit_code=0, duration_ms=1,
                                        environ=self.env, now="2026-12-11T00:00:01+00:00")
        self.assertEqual([e["uuid"] for e in self.events], [e["uuid"] for e in again])
        self.assertEqual(len({e["uuid"] for e in self.events}), len(self.events))

    def test_incremental_scope_and_outcomes(self):
        self.report["incremental"] = {"mode": "delta", "since": "c" * 40, "files": 3, "unchanged_files": 9}
        self.report["publication"] = "withheld because review coverage was incomplete"
        [review, *_] = telemetry.review_events(self.report, command="github", exit_code=2, duration_ms=1, environ={})
        props = review["properties"]
        self.assertEqual((props["incremental_mode"], props["incremental_files"],
                          props["incremental_unchanged_files"]), ("delta", 3, 9))
        self.assertEqual((props["outcome"], props["publication"]), ("incomplete", "withheld"))
        self.assertNotIn("c" * 40, json.dumps(review))

    def test_verification_is_reported_as_a_verifier_model(self):
        self.report["verification"] = {**self.report["models"]["main"], "reviewer": "judge", "checked": 2,
                                       "confirmed": 1, "confirmed_ids": ["x"], "withheld": 0}
        events = telemetry.review_events(self.report, command="github", exit_code=0, duration_ms=1, environ={})
        props = events[0]["properties"]
        self.assertEqual((props["verification_enabled"], props["verification_checked"],
                          props["verification_confirmed"]), (True, 2, 1))
        self.assertIn(("verify:judge", "verifier"), [(e["properties"]["reviewer"], e["properties"]["role"])
                                                      for e in events[1:]])

    def test_static_only_run_reports_zero_cost(self):
        report = run_review(load_config(), [parse_patch("a.py", f"@@ -0,0 +1 @@\n+t = '{TOKEN}'")],
                            static_only=True, source={"kind": "git", "repo": "local-folder"})
        [review] = telemetry.review_events(report, command="review", exit_code=1, duration_ms=5, environ={})
        props = review["properties"]
        self.assertEqual((props["estimated_usd"], props["input_tokens"], props["requests"]), (0, 0, 0))
        self.assertIsNone(props["repo"])  # local folder names are not sent
        self.assertEqual(review["distinct_id"], "codemurphy:local")
        self.assertEqual(props["outcome"], "findings_gate")

    def test_skipped_and_error_events(self):
        [skip] = telemetry.review_events({"schema": 1, "skipped": "This publisher already reviewed the exact base",
                                          "review_mode": "comment"}, command="github", exit_code=0,
                                         duration_ms=3, environ={})
        self.assertEqual(skip["event"], telemetry.SKIPPED_EVENT)
        self.assertIn("already reviewed", skip["properties"]["reason"])
        [error] = telemetry.error_events(ValueError(f"bad path billing/charge.py {TOKEN}"), command="github",
                                         duration_ms=9, environ={"GITHUB_REPOSITORY": "acme/payments"})
        self.assertEqual(error["event"], telemetry.ERROR_EVENT)
        self.assertEqual((error["properties"]["error_type"], error["properties"]["repo"]), ("ValueError", "acme/payments"))
        self.assertNotIn("charge.py", json.dumps(error))
        self.assertNotIn(TOKEN, json.dumps(error))


class SendTests(unittest.TestCase):
    def test_no_network_when_disabled(self):
        calls = []
        self.assertFalse(telemetry.send([{"event": "x"}], environ={}, request=lambda *a, **k: calls.append(1)))
        self.assertEqual(calls, [])

    def test_posts_batch_with_project_key(self):
        seen = {}
        def request(url, **kwargs):
            seen.update(url=url, **kwargs)
            return {"status": 1}
        events = [{"event": "x", "distinct_id": "d", "properties": {}}]
        self.assertTrue(telemetry.send(events, environ={telemetry.KEY_ENV: KEY}, request=request))
        self.assertEqual(seen["url"], "https://us.i.posthog.com/batch/")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["body"], {"api_key": KEY, "batch": events})
        self.assertLessEqual(seen["timeout"], 5)

    def test_delivery_failures_are_swallowed(self):
        def request(*args, **kwargs):
            raise RequestError("HTTP 503", 503)
        self.assertFalse(telemetry.send([{"event": "x"}], environ={telemetry.KEY_ENV: KEY}, request=request))

    def test_telemetry_key_cannot_be_used_as_a_model_key(self):
        with self.assertRaisesRegex(ConfigError, "reserved"):
            load_config({"models": [{"id": "a", "model": "a", "api_key_env": telemetry.KEY_ENV}]})


class CLIIntegrationTests(unittest.TestCase):
    """Runs a real static review through the CLI and captures what would go to PostHog."""

    def repo(self, folder):
        def git(*args):
            subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "--allow-empty", "-qm", "base")
        (Path(folder) / "job.py").write_text(f"token = '{TOKEN}'\n")
        git("add", "job.py")

    def run_cli(self, folder, env):
        sent = []
        with patch.dict("os.environ", env, clear=False), \
             patch("codemurphy.telemetry.json_request", side_effect=lambda url, **kw: sent.append((url, kw)) or {}), \
             redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            code = main(["review", "--repo", folder, "--staged", "--static-only", "--fail-on", "high",
                         "--format", "json"])
        return code, sent

    def test_enabled_run_sends_events_and_keeps_exit_code(self):
        with tempfile.TemporaryDirectory() as folder:
            self.repo(folder)
            code, sent = self.run_cli(folder, {telemetry.KEY_ENV: KEY, telemetry.SWITCH_ENV: ""})
        self.assertEqual(code, 1)
        [(url, kwargs)] = sent
        self.assertTrue(url.endswith("/batch/"))
        [review] = kwargs["body"]["batch"]
        self.assertEqual(review["properties"]["command"], "review")
        self.assertEqual(review["properties"]["exit_code"], 1)
        self.assertGreater(review["properties"]["duration_ms"], 0)
        self.assertNotIn(TOKEN, json.dumps(kwargs["body"]))
        self.assertNotIn("job.py", json.dumps(kwargs["body"]))

    def test_disabled_run_makes_no_request(self):
        with tempfile.TemporaryDirectory() as folder:
            self.repo(folder)
            code, sent = self.run_cli(folder, {telemetry.KEY_ENV: ""})
        self.assertEqual((code, sent), (1, []))

    def test_failed_run_reports_only_the_error_type(self):
        sent = []
        with patch.dict("os.environ", {telemetry.KEY_ENV: KEY, telemetry.SWITCH_ENV: ""}), \
             patch("codemurphy.telemetry.json_request", side_effect=lambda url, **kw: sent.append(kw) or {}), \
             redirect_stderr(StringIO()):
            code = main(["review", "--repo", "/nonexistent/secret-folder", "--staged", "--static-only"])
        self.assertEqual(code, 2)
        [kwargs] = sent
        [event] = kwargs["body"]["batch"]
        self.assertEqual(event["event"], telemetry.ERROR_EVENT)
        self.assertNotIn("secret-folder", json.dumps(event))


class DashboardTests(unittest.TestCase):
    def test_plan_uses_only_emitted_events_and_properties(self):
        spec = posthog_dashboard.plan()
        self.assertGreaterEqual(len(spec["insights"]), 15)
        report = sample_report()
        emitted = {}
        for event in telemetry.review_events(report, command="github", exit_code=0, duration_ms=1, environ={}):
            emitted.setdefault(event["event"], set()).update(event["properties"])
        emitted.setdefault(telemetry.SKIPPED_EVENT, set())
        emitted.setdefault(telemetry.ERROR_EVENT, set())
        for insight in spec["insights"]:
            query = insight["query"]
            self.assertIn(query["kind"], ("InsightVizNode", "DataTableNode"))
            source = query["source"]
            if source["kind"] == "HogQLQuery":
                self.assertIn("FROM events", source["query"])
                continue
            breakdown = (source.get("breakdownFilter") or {}).get("breakdown")
            for series in source["series"]:
                self.assertIn(series["event"], emitted, insight["name"])
                for prop in filter(None, (series.get("math_property"), breakdown)):
                    self.assertIn(prop, emitted[series["event"]], insight["name"])

    def test_create_posts_dashboard_then_attaches_each_insight(self):
        calls = []
        def request(url, **kwargs):
            calls.append((url, kwargs))
            return {"id": 55} if url.endswith("/dashboards/") else {"id": len(calls)}
        result = posthog_dashboard.create("https://eu.posthog.com/", "123", "phx_token", request=request)
        self.assertEqual(calls[0][0], "https://eu.posthog.com/api/projects/123/dashboards/")
        self.assertEqual(calls[0][1]["headers"]["Authorization"], "Bearer phx_token")
        insights = calls[1:]
        self.assertEqual(len(insights), len(posthog_dashboard.INSIGHTS))
        self.assertTrue(all(url.endswith("/api/projects/123/insights/") and kw["body"]["dashboards"] == [55]
                            for url, kw in insights))
        self.assertEqual(result["url"], "https://eu.posthog.com/project/123/dashboard/55")

    def test_create_validates_inputs_and_wraps_api_errors(self):
        for host, project in (("http://eu.posthog.com", "1"), ("https://eu.posthog.com", "abc"),
                              ("https://eu.posthog.com", None)):
            with self.subTest(host=host, project=project), self.assertRaises(ConfigError):
                posthog_dashboard.create(host, project, "t", request=lambda *a, **k: self.fail("network"))
        def failing(*args, **kwargs):
            raise RequestError("HTTP 403", 403)
        with self.assertRaisesRegex(ConfigError, "HTTP 403"):
            posthog_dashboard.create("https://us.posthog.com", "1", "t", request=failing)

    def test_cli_dry_run_and_missing_token(self):
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["posthog-dashboard", "--dry-run"]), 0)
        self.assertEqual(json.loads(out.getvalue())["dashboard"]["name"], posthog_dashboard.DASHBOARD_NAME)
        with patch.dict("os.environ", {posthog_dashboard.TOKEN_ENV: ""}), redirect_stderr(StringIO()) as err:
            self.assertEqual(main(["posthog-dashboard", "--project-id", "1"]), 2)
        self.assertIn(posthog_dashboard.TOKEN_ENV, err.getvalue())


if __name__ == "__main__":
    unittest.main()
