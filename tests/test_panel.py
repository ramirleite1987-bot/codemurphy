import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from codemurphy import panel, runs
from codemurphy.config import ConfigError
from codemurphy.http import RequestError
from http.server import ThreadingHTTPServer

REPO = "acme/payments"
CONFIG = {"primary": "main", "models": [
    {"id": "main", "provider": "openai-compatible", "model": "gpt-5-mini", "api_key_env": "OPENAI_API_KEY"}],
    "review": {"min_severity": "medium"}}


def settings(**changes):
    return panel.load_settings({"repos": [REPO, "acme/web"], "allowed_hosts": ["vps01", "vps01.tail1234.ts.net"],
                                "posthog": {"host": "https://us.posthog.com", "project_id": 42}, **changes})


class FakeGitHub:
    """Records the GitHub REST calls the panel makes, against one repository."""

    def __init__(self, files=None, pulls=None, missing=False, secrets=("OPENAI_API_KEY",)):
        self.calls = []
        self.secrets = secrets
        self.files = {".codemurphy.json": json.dumps(CONFIG)} if files is None else files
        self.pulls = pulls or []
        self.missing = missing

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=None, limit=None):
        assert url.startswith("https://api.github.com/"), url
        assert headers["Authorization"] == "Bearer ghs_panel"
        path = url[len("https://api.github.com"):]
        self.calls.append((method, path, body))
        if self.missing:
            raise RequestError("HTTP 404", 404)
        if path == f"/repos/{REPO}":
            return {"default_branch": "main"}
        if path.startswith(f"/repos/{REPO}/contents/") and method == "GET":
            name = path.split("/contents/")[1].split("?")[0]
            if name not in self.files:
                raise RequestError("HTTP 404", 404)
            return {"sha": "f" * 40, "content": base64.b64encode(self.files[name].encode()).decode()}
        if path.startswith(f"/repos/{REPO}/pulls?"):
            return self.pulls
        if path.startswith(f"/repos/{REPO}/actions/secrets/"):
            if self.secrets is None:
                raise RequestError("HTTP 403", 403)
            name = path.rsplit("/", 1)[1]
            if name in self.secrets:
                return {"name": name, "created_at": "2026-12-01T00:00:00Z"}
            raise RequestError("HTTP 404", 404)
        if path.startswith(f"/repos/{REPO}/actions/variables/"):
            if self.secrets is None:
                raise RequestError("HTTP 403", 403)
            name = path.rsplit("/", 1)[1]
            if name in self.secrets:
                return {"name": name, "value": "Iv1.client"}
            raise RequestError("HTTP 404", 404)
        if path == f"/repos/{REPO}/git/ref/heads/main":
            return {"object": {"sha": "a" * 40}}
        if path == f"/repos/{REPO}/git/refs":
            return {"ref": body["ref"]}
        if path.startswith(f"/repos/{REPO}/contents/") and method == "PUT":
            return {"content": {}}
        if path == f"/repos/{REPO}/pulls" and method == "POST":
            return {"number": 7, "html_url": f"https://github.com/{REPO}/pull/7"}
        raise AssertionError(f"unexpected {method} {path}")


def changed():
    value = json.loads(json.dumps(CONFIG))
    value["models"].append({"id": "claude", "provider": "anthropic", "model": "claude-sonnet-4-6",
                            "api_key_env": "ANTHROPIC_API_KEY"})
    value["review"]["verify_with"] = "claude"
    return value


class SettingsTests(unittest.TestCase):
    def test_valid_settings_and_defaults(self):
        s = settings()
        self.assertEqual((s["listen"], s["config_path"]), ("127.0.0.1", ".codemurphy.json"))
        self.assertEqual(s["posthog"], {"host": "https://us.posthog.com", "project_id": 42})

    def test_rejects_unsafe_settings(self):
        for bad in ({"listen": "0.0.0.0"}, {"repos": []}, {"repos": ["not a repo"]}, {"config_path": "../x"},
                    {"posthog": {"host": "http://us.posthog.com", "project_id": 1}},
                    {"posthog": {"host": "https://us.posthog.com", "project_id": "1"}},
                    {"allowed_hosts": ["evil host"]}, {"port": 0}, {"unknown": 1}, {"dashboard_url": "http://x"},
                    {"config_paths": {"someone/else": ".codemurphy.json"}}, {"config_paths": {REPO: "/etc/x"}},
                    {"config_paths": [REPO]}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                settings(**bad)

    def test_per_repository_config_path(self):
        s = settings(config_paths={REPO: ".codemurphy.openrouter.json"})
        github = FakeGitHub(files={".codemurphy.openrouter.json": json.dumps(CONFIG)})
        app = panel.Panel(s, github=panel.GitHubClient("ghs_panel", github), posthog_token="")
        self.assertEqual(app.config_path(REPO), ".codemurphy.openrouter.json")
        self.assertEqual(app.config_path("acme/web"), ".codemurphy.json")
        data = app.get("/api/config", {"repo": [REPO]})
        self.assertEqual((data["path"], data["config"]), (".codemurphy.openrouter.json", CONFIG))
        pr = app.post("/api/propose", {"repo": REPO, "config": changed(), "summary": "verifier"})
        [put] = [c for c in github.calls if c[0] == "PUT"]
        self.assertIn("/contents/.codemurphy.openrouter.json", put[1])
        self.assertEqual(pr["number"], 7)

    def test_secrets_come_from_systemd_credentials_first(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "github-token").write_text("from-credential\n")
            with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": folder, "CODEMURPHY_PANEL_GITHUB_TOKEN": "env"}):
                self.assertEqual(panel._secret("github-token", "CODEMURPHY_PANEL_GITHUB_TOKEN"), "from-credential")
                self.assertEqual(panel._secret("posthog-key", "CODEMURPHY_PANEL_GITHUB_TOKEN"), "env")


class ConfigChangeTests(unittest.TestCase):
    def test_validation_uses_the_action_rules(self):
        self.assertTrue(panel.validate_config(CONFIG).endswith("\n"))
        bad_cases = [
            {"models": []},
            {"models": [{"id": "x", "model": "m", "api_key_env": "MY_OWN_KEY",
                         "base_url": "https://llm.example.com/v1"}]},
            {"models": [{"id": "x", "model": "m", "api_key_env": "GITHUB_TOKEN"}]},
            {"models": [{"id": "x", "provider": "anthropic", "model": "m", "reasoning_effort": "high"}]},
            {**CONFIG, "review": {"verify_with": "main"}},
            "not an object",
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad), self.assertRaises(panel.PanelError):
                panel.validate_config(bad)

    def test_workflow_settings_are_validated(self):
        self.assertIn('"runner": "vps"', panel.validate_config({**CONFIG, "workflow": {"review": False, "runner": "vps"}}))
        for bad in ({"runner": "my-laptop"}, {"review": "yes"}, {"labels": ["self-hosted"]}, []):
            with self.subTest(bad=bad), self.assertRaises(panel.PanelError):
                panel.validate_config({**CONFIG, "workflow": bad})

    def test_app_identity_reports_presence_only(self):
        github = FakeGitHub(secrets=(panel.APP_SECRET, panel.APP_VARIABLE))
        client = panel.GitHubClient("ghs_panel", github)
        self.assertEqual(panel.app_identity(client, REPO), {"private_key": True, "client_id": True})
        unknown = panel.app_identity(panel.GitHubClient("ghs_panel", FakeGitHub(secrets=None)), REPO)
        self.assertEqual(unknown, {"private_key": None, "client_id": None})

    def test_secret_status_reads_metadata_only(self):
        two = {"models": [*CONFIG["models"], {"id": "or", "provider": "openrouter", "model": "deepseek/x",
                                              "api_key_env": "OPENROUTER_API_KEY"}], "primary": "main"}
        github = FakeGitHub(secrets=("OPENAI_API_KEY",))
        client = panel.GitHubClient("ghs_panel", github)
        self.assertEqual(panel.secret_status(client, REPO, two), {"OPENAI_API_KEY": True, "OPENROUTER_API_KEY": False})
        self.assertTrue(all(method == "GET" for method, _, _ in github.calls))
        unknown = panel.secret_status(panel.GitHubClient("ghs_panel", FakeGitHub(secrets=None)), REPO, CONFIG)
        self.assertEqual(unknown, {"OPENAI_API_KEY": None})
        # Only names the Action exposes are looked up; a hand-edited config cannot probe other secrets.
        odd = {"models": [{"id": "x", "model": "m", "api_key_env": "DEPLOY_KEY"}]}
        github = FakeGitHub()
        self.assertEqual(panel.secret_status(panel.GitHubClient("ghs_panel", github), REPO, odd), {})
        self.assertEqual(github.calls, [])
        self.assertEqual(panel.secret_status(panel.GitHubClient("ghs_panel", github), REPO, None), {})

    def test_read_repo_reports_config_and_pending_panel_prs(self):
        github = FakeGitHub(pulls=[{"number": 3, "title": "x", "html_url": "u", "head": {"ref": "codemurphy-panel/1"}},
                                   {"number": 4, "title": "y", "html_url": "v", "head": {"ref": "feature"}}])
        state = panel.read_repo(panel.GitHubClient("ghs_panel", github), REPO, ".codemurphy.json")
        self.assertEqual((state["branch"], state["config"], state["sha"]), ("main", CONFIG, "f" * 40))
        self.assertEqual([p["number"] for p in state["pending"]], [3])

    def test_read_repo_without_a_config_file(self):
        state = panel.read_repo(panel.GitHubClient("ghs_panel", FakeGitHub(files={})), REPO, ".codemurphy.json")
        self.assertIsNone(state["config"])
        self.assertIsNone(state["sha"])

    def test_propose_opens_a_pull_request_with_the_validated_file(self):
        github = FakeGitHub()
        result = panel.propose_change(panel.GitHubClient("ghs_panel", github), REPO, ".codemurphy.json", changed(),
                                      "add Claude as verifier", now=datetime(2026, 12, 12, 1, 2, 3, tzinfo=timezone.utc))
        self.assertEqual(result, {"number": 7, "url": f"https://github.com/{REPO}/pull/7",
                                  "branch": "codemurphy-panel/20261212-010203"})
        writes = [(m, p, b) for m, p, b in github.calls if m != "GET"]
        self.assertEqual([m for m, _, _ in writes], ["POST", "PUT", "POST"])
        self.assertEqual(writes[0][2], {"ref": "refs/heads/codemurphy-panel/20261212-010203", "sha": "a" * 40})
        put = writes[1][2]
        self.assertEqual((put["branch"], put["sha"]), ("codemurphy-panel/20261212-010203", "f" * 40))
        self.assertEqual(json.loads(base64.b64decode(put["content"])), changed())
        self.assertEqual(writes[2][2]["base"], "main")
        self.assertIn("add Claude as verifier", writes[2][2]["title"])

    def test_propose_refuses_invalid_or_unchanged_config_before_writing(self):
        for config, message in ((CONFIG, "Nothing changed"), ({"models": []}, "at least one model")):
            github = FakeGitHub()
            with self.subTest(message=message), self.assertRaisesRegex(panel.PanelError, message):
                panel.propose_change(panel.GitHubClient("ghs_panel", github), REPO, ".codemurphy.json", config)
            self.assertTrue(all(m == "GET" for m, _, _ in github.calls))

    def test_missing_token_and_github_errors(self):
        with self.assertRaises(panel.PanelError) as no_token:
            panel.GitHubClient(None).call("/user")
        self.assertEqual(no_token.exception.status, 503)
        def failing(*args, **kwargs):
            raise RequestError("HTTP 500", 500)
        with self.assertRaises(panel.PanelError) as upstream:
            panel.GitHubClient("t", failing).call("/user")
        self.assertEqual(upstream.exception.status, 502)


class MetricsTests(unittest.TestCase):
    def test_summary_measures_coverage_and_confirmation_separately_from_latency(self):
        queries = panel.metric_queries(7, REPO)
        summary = queries["summary"]
        self.assertIn("quantile(0.95)(toFloat(properties.duration_ms))", summary)
        self.assertIn("quantile(0.95)(toFloat(properties.wall_ms))", queries["models"])
        # Lines whose earlier result was kept are covered too; events before 0.17.0 do not have them.
        self.assertIn("sum(toFloat(properties.reviewed_lines) + coalesce(toFloat(properties.reused_lines), 0))", summary)
        self.assertIn("nullIf(sum(toFloat(properties.eligible_lines)), 0)", summary)
        self.assertIn("nullIf(sum(toFloat(properties.requests)), 0)", queries["models"])
        for prop in ("verification_checked", "verification_confirmed"):
            self.assertIn(f"sumIf(toFloat(properties.{prop})", summary)
        self.assertEqual(summary.count("toFloat(properties.failed_requests) = 0"), 2)
        recent = runs.telemetry_queries("true")["runs"]
        self.assertIn("coalesce(properties.review_verdict, properties.publication) AS publication", recent)

    def test_queries_are_bounded_and_filtered(self):
        queries = panel.metric_queries(30, REPO)
        self.assertEqual(set(queries), {"summary", "models"})
        for sql in queries.values():
            self.assertIn("INTERVAL 30 DAY", sql)
            self.assertIn(f"properties.repo = '{REPO}'", sql)
        for days, repo in ((0, None), (91, None), ("30", None), (30, "x' OR 1=1 --")):
            with self.subTest(days=days, repo=repo), self.assertRaises(panel.PanelError):
                panel.metric_queries(days, repo)

    def test_reads_every_query_from_posthog(self):
        seen = []
        def request(url, **kwargs):
            seen.append((url, kwargs))
            return {"columns": ["runs"], "results": [[3]]}
        result = panel.read_metrics({"host": "https://eu.posthog.com", "project_id": 9}, "phx_x", 7, request=request)
        self.assertTrue(result["configured"])
        self.assertEqual(result["summary"], {"columns": ["runs"], "rows": [[3]]})
        self.assertEqual(len(seen), 2)
        url, kwargs = seen[0]
        self.assertEqual(url, "https://eu.posthog.com/api/projects/9/query/")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer phx_x")
        self.assertEqual(kwargs["body"]["query"]["kind"], "HogQLQuery")

    def test_not_configured_without_project_or_key(self):
        self.assertEqual(panel.read_metrics(None, "k", 7), {"configured": False})
        self.assertEqual(panel.read_metrics({"host": "h", "project_id": 1}, None, 7), {"configured": False})


class HTTPTests(unittest.TestCase):
    """Starts the real server on a free loopback port."""

    @contextmanager
    def server(self, github=None, metrics=None):
        github = github or FakeGitHub()
        instance = panel.Panel(settings(), github=panel.GitHubClient("ghs_panel", github), posthog_token="phx_x",
                               metrics_request=metrics or (lambda url, **kw: {"columns": ["n"], "results": [[1]]}))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), panel.make_handler(instance, log=False))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield httpd.server_address[1], github
        finally:
            httpd.shutdown()
            httpd.server_close()

    def call(self, port, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        data = None if body is None else json.dumps(body).encode()
        base = {"Host": "vps01:6811"}
        if body is not None:
            base.update({"Content-Type": "application/json", "X-CodeMurphy-Panel": "1"})
        conn.request(method, path, body=data, headers={**base, **(headers or {})})
        reply = conn.getresponse()
        raw = reply.read()
        conn.close()
        return reply.status, dict(reply.getheaders()), raw

    def test_page_and_api_with_security_headers(self):
        with self.server() as (port, _):
            status, headers, raw = self.call(port, "GET", "/")
            self.assertEqual(status, 200)
            self.assertIn(b"CodeMurphy", raw)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            for asset in ("/app.js", "/assistants.js", "/activity.js", "/logo.svg", "/app.css"):
                self.assertEqual(self.call(port, "GET", asset)[0], 200)
            status, _, raw = self.call(port, "GET", "/api/state")
            state = json.loads(raw)
            self.assertEqual((status, state["repos"], state["metrics"], state["github"]), (200, [REPO, "acme/web"], True, True))
            self.assertNotIn("ghs_panel", raw.decode())
            self.assertNotIn("phx_x", raw.decode())

    def test_unknown_host_is_refused(self):
        with self.server() as (port, _):
            for host in ("evil.example", "vps01.evil.example"):
                with self.subTest(host=host):
                    self.assertEqual(self.call(port, "GET", "/api/state", headers={"Host": host})[0], 421)
            self.assertEqual(self.call(port, "GET", "/api/state", headers={"Host": "100.64.0.1:6811"})[0], 200)
            self.assertEqual(self.call(port, "GET", "/", headers={"Host": "vps01.tail1234.ts.net"})[0], 200)

    def test_post_requires_panel_header_and_same_origin(self):
        with self.server() as (port, github):
            body = {"repo": REPO, "config": changed()}
            self.assertEqual(self.call(port, "POST", "/api/propose", body, {"X-CodeMurphy-Panel": "0"})[0], 403)
            self.assertEqual(self.call(port, "POST", "/api/propose", body, {"Content-Type": "text/plain"})[0], 403)
            self.assertEqual(self.call(port, "POST", "/api/propose", body, {"Origin": "https://evil.example"})[0], 403)
            self.assertFalse([c for c in github.calls if c[0] != "GET"])
            status, _, raw = self.call(port, "POST", "/api/propose", body, {"Origin": "http://vps01:6811"})
            self.assertEqual((status, json.loads(raw)["number"]), (200, 7))

    def test_only_allowed_repositories(self):
        with self.server() as (port, github):
            status, _, raw = self.call(port, "GET", "/api/config?repo=someone/else")
            self.assertEqual(status, 403)
            self.assertEqual(self.call(port, "POST", "/api/propose", {"repo": "someone/else", "config": changed()})[0], 403)
            self.assertEqual(self.call(port, "GET", "/api/metrics?repo=someone/else")[0], 403)
            self.assertFalse(github.calls)

    def test_config_validate_and_metrics_endpoints(self):
        with self.server() as (port, _):
            status, _, raw = self.call(port, "GET", f"/api/config?repo={REPO}")
            self.assertEqual((status, json.loads(raw)["config"]), (200, CONFIG))
            self.assertEqual(json.loads(raw)["secrets"], {"OPENAI_API_KEY": True})
            self.assertEqual(json.loads(raw)["identity"], {"private_key": False, "client_id": False})
            self.assertNotIn("Iv1.client", raw.decode() if isinstance(raw, bytes) else raw)
            self.assertEqual(self.call(port, "POST", "/api/validate", {"config": CONFIG})[0], 200)
            status, _, raw = self.call(port, "POST", "/api/validate", {"config": {"models": []}})
            self.assertEqual(status, 400)
            self.assertIn("at least one model", json.loads(raw)["error"])
            status, _, raw = self.call(port, "GET", f"/api/metrics?days=7&repo={REPO}")
            self.assertEqual((status, json.loads(raw)["days"]), (200, 7))
            self.assertEqual(self.call(port, "GET", "/api/metrics?days=500")[0], 400)

    def test_other_methods_and_oversized_bodies(self):
        with self.server() as (port, _):
            self.assertEqual(self.call(port, "DELETE", "/api/state")[0], 405)
            self.assertEqual(self.call(port, "GET", "/etc/passwd")[0], 404)
            self.assertEqual(self.call(port, "POST", "/api/validate", {"config": "x" * (panel.MAX_BODY + 10)})[0], 413)


if __name__ == "__main__":
    unittest.main()
