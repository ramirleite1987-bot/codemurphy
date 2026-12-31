import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from codemurphy import __version__, catalog, installer, panel, sealedbox
from codemurphy.config import BASE_CONFIG_KEY_ENVS, ConfigError, load_config
from codemurphy.http import RequestError
from codemurphy.providers import ModelError, call

ROOT = Path(__file__).resolve().parents[1]
REPO = "acme/api"
KEY = "synthetic-go-key"
OLD, NEW = "a" * 40, "b" * 40
RELEASE = {"sha": NEW, "version": "0.12.0"}
SECRET = bytes(range(32))
LIST = {"object": "list", "data": [
    {"id": "kimi-k3", "object": "model", "name": "Kimi K3", "type": "chat", "limit": {"context": 256000, "output": 64000},
     "go": {"zdr": True, "training": False}, "cost": {"text": {"input": {"price": 1}, "output": {"price": 3}}}},
    {"id": "jev-1.16", "name": "Jev", "type": "decision"},
    {"id": "bare-model", "object": "model"},
    {"id": "free-one", "name": "A Free", "type": "chat", "go": {"zdr": False, "training": True},
     "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
    {"id": "bad id\n", "type": "chat"}, "junk"]}
OLD_CONFIG = {"primary": "m", "models": [{"id": "m", "provider": "cline", "model": "cline-pass/x"}]}
GO_CONFIG = {"primary": "m", "models": [{"id": "m", "provider": "opencode-go", "model": "kimi-k3"}]}


def go_model(**changes):
    return load_config({"models": [{"id": "go", "provider": "opencode-go", "model": "glm-5.3", **changes}]}).models[0]


class ProviderTests(unittest.TestCase):
    def send(self, model):
        with patch.dict("os.environ", {"OPENCODE_API_KEY": KEY}), patch("codemurphy.providers.json_request") as request:
            request.return_value = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 8, "completion_tokens": 4}}
            reply = call(model, "system", "diff", 5)
        return reply, request.call_args.args[0], request.call_args.kwargs

    def test_request_follows_the_go_contract(self):
        reply, url, sent = self.send(go_model(reasoning_effort="low"))
        self.assertEqual(url, "https://opencode.ai/inference/go/openai/v1/chat/completions")
        self.assertEqual(sent["headers"]["Authorization"], "Bearer " + KEY)
        self.assertEqual(sent["headers"]["User-Agent"], "codemurphy/" + __version__)
        self.assertEqual((sent["body"]["model"], sent["body"]["reasoning_effort"]), ("glm-5.3", "low"))
        self.assertEqual((reply.input_tokens, reply.output_tokens), (8, 4))
        again = self.send(go_model())[2]
        # Its DeepSeek models refuse response_format: only the prompt asks for JSON, unless the model has an option for it.
        self.assertNotIn("response_format", sent["body"])
        self.assertTrue(sent["headers"]["x-opencode-session"])
        self.assertEqual(sent["headers"]["x-opencode-session"], again["headers"]["x-opencode-session"])

    def test_the_opencode_config_prefix_is_accepted(self):
        self.assertEqual(go_model(model="opencode-go/kimi-k3").model, "kimi-k3")
        with self.assertRaises(ConfigError):
            go_model(model="opencode-go/")

    def test_the_key_only_goes_to_opencode(self):
        for change in ({"base_url": "https://example.test/v1"}, {"api_key_env": None}):
            with self.subTest(change=change), self.assertRaisesRegex(ConfigError, "OpenCode Go"):
                go_model(**change)
        with self.assertRaisesRegex(ConfigError, "dedicated API key"):
            load_config({"models": [{"id": "x", "model": "m", "base_url": "https://example.test/v1",
                                     "api_key_env": "OPENCODE_API_KEY"}]})
        with patch.dict("os.environ", {"OPENCODE_API_KEY": ""}), self.assertRaisesRegex(ModelError, "OPENCODE_API_KEY"):
            call(go_model(), "s", "d", 5)

    def test_actions_and_example_know_the_provider(self):
        for name in ("action.yml", "changelog/action.yml"):
            self.assertIn("OPENCODE_API_KEY: '${{ inputs.opencode-api-key }}'", (ROOT / name).read_text())
        self.assertIn("OPENCODE_API_KEY", BASE_CONFIG_KEY_ENVS)
        self.assertEqual(load_config((ROOT / "examples/opencode-go.json").read_text()).models[0].provider, "opencode-go")


class CatalogTests(unittest.TestCase):
    def test_keeps_chat_models_with_the_fields_of_the_page(self):
        seen = {}

        def request(url, **kwargs):
            seen.update(kwargs, url=url)
            return LIST
        models = catalog.list_models("opencode-go", KEY, request)
        self.assertEqual([m["id"] for m in models], ["free-one", "bare-model", "kimi-k3"])
        self.assertEqual(models[2], {"id": "kimi-k3", "name": "Kimi K3", "context": 256000, "output": 64000, "zdr": True,
                                     "training": False, "free": False})
        self.assertEqual((models[0]["free"], models[0]["training"], models[1]["zdr"]), (True, True, None))
        self.assertEqual((seen["url"], seen["headers"]["Authorization"]),
                         ("https://opencode.ai/inference/go/v1/models", "Bearer " + KEY))
        catalog.list_models("opencode-go", None, lambda url, headers, **_: self.assertNotIn("Authorization", headers) or LIST)

    def test_errors(self):
        def failing(status):
            def request(*args, **kwargs):
                raise RequestError(f"HTTP {status}", status)
            return request
        for status, expected in ((401, 401), (403, 403), (500, 502)):
            with self.subTest(status=status), self.assertRaises(panel.PanelError) as caught:
                catalog.list_models("opencode-go", KEY, failing(status))
            self.assertEqual(caught.exception.status, expected)
            self.assertNotIn(KEY, str(caught.exception))
        for reply in ([], {"data": {}}, None):
            with self.subTest(reply=reply), self.assertRaises(panel.PanelError):
                catalog.list_models("opencode-go", None, lambda *a, **k: reply)
        with self.assertRaises(panel.PanelError):
            catalog.list_models("cline")


WORKFLOW = f"""jobs:
  review:
    steps:
      - uses: actions/checkout@{OLD} # v7.0.1
      - uses: ramirleite1987-bot/codemurphy/settings@{OLD} # v0.10.0
      - uses: ramirleite1987-bot/codemurphy@{OLD} # v0.10.0
        with:
          trusted-base: main
          cline-api-key: ${{{{ secrets.CLINE_API_KEY }}}}
          mode: primary
"""


class WorkflowTests(unittest.TestCase):
    def test_adds_the_key_and_moves_every_old_pin(self):
        text = installer.upgrade_workflow(WORKFLOW, ["opencode-go"], RELEASE)
        self.assertIn("          cline-api-key: ${{ secrets.CLINE_API_KEY }}\n"
                      "          opencode-api-key: ${{ secrets.OPENCODE_API_KEY }}\n          mode: primary\n", text)
        self.assertIn(f"codemurphy/settings@{NEW} # v0.12.0\n", text)
        self.assertIn(f"codemurphy@{NEW} # v0.12.0\n", text)
        self.assertIn(f"actions/checkout@{OLD} # v7.0.1", text)
        self.assertEqual(installer.upgrade_workflow(text, ["opencode-go"], RELEASE), text)

    def test_newer_pins_stay_and_line_endings_are_kept(self):
        newer = WORKFLOW.replace("v0.10.0", "v0.13.0")
        self.assertIn(f"codemurphy@{OLD} # v0.13.0", installer.upgrade_workflow(newer, ["opencode-go"], RELEASE))
        windows = installer.upgrade_workflow(WORKFLOW.replace("\n", "\r\n"), ["opencode-go"], RELEASE)
        self.assertEqual(windows.replace("\r\n", "\n"), installer.upgrade_workflow(WORKFLOW, ["opencode-go"], RELEASE))
        self.assertNotIn("\n", windows.replace("\r\n", ""))

    def test_refuses_what_would_stop_the_reviews(self):
        with self.assertRaisesRegex(installer.InstallError, "v0.12.0"):
            installer.upgrade_workflow(WORKFLOW, ["opencode-go"], {"sha": NEW, "version": "0.11.0"})
        with self.assertRaisesRegex(installer.InstallError, "opencode-api-key"):
            installer.upgrade_workflow("jobs: {}\n", ["opencode-go"], RELEASE)

    def test_wizard_passes_the_key_and_gives_any_model_room_to_reason(self):
        for primary in ({"preset": "opencode-go"}, {"provider": "opencode-go", "model": "kimi-k3"}):
            with self.subTest(primary=primary):
                opts = installer.normalize({"repo": REPO, "primary": primary, "secrets": {"OPENCODE_API_KEY": KEY}})
                config = load_config(installer.build_config(opts))
                self.assertEqual((config.models[0].max_output_tokens, config.timeout), (32000, 300))
                self.assertIn("opencode-api-key: ${{ secrets.OPENCODE_API_KEY }}",
                              installer.render_workflow(opts, RELEASE, "main"))


class FakeGitHub:
    token = "ghs_panel"

    def __init__(self, workflow=WORKFLOW, tag="v0.12.0"):
        self.files = {".codemurphy.json": json.dumps(OLD_CONFIG)}
        if workflow is not None:
            self.files[installer.WORKFLOW_PATH] = workflow
        self.tag, self.writes = tag, []

    def call(self, path, method="GET", body=None):
        if method != "GET":
            self.writes.append((method, path, body))
            return {"number": 9, "html_url": "https://github.com/acme/api/pull/9"}
        if "/contents/" in path:
            name = path.split("/contents/")[1].split("?")[0]
            if name not in self.files:
                raise panel.PanelError("Not found", 404)
            return {"sha": name, "content": base64.b64encode(self.files[name].encode()).decode()}
        if "/tags" in path:
            return [{"name": self.tag, "commit": {"sha": NEW}}]
        if path.endswith("/public-key"):
            return {"key_id": "k", "key": base64.b64encode(sealedbox.public_key(SECRET)).decode()}
        if "/git/ref/" in path:
            return {"object": {"sha": OLD}}
        if "/pulls?" in path:
            return []
        if "/actions/secrets/" in path:
            raise panel.PanelError("Not found", 404)
        return {"default_branch": "main", "permissions": {"push": True}}

    def put(self):
        return {p.split("/contents/")[1]: base64.b64decode(b["content"]).decode()
                for m, p, b in self.writes if m == "PUT" and "/contents/" in p}


class PanelTests(unittest.TestCase):
    def make(self, github=None, status=None):
        def request(url, **kwargs):
            if status:
                raise RequestError(f"HTTP {status}", status)
            return LIST
        self.github = github or FakeGitHub()
        return panel.Panel(panel.load_settings({"repos": [REPO]}), github=self.github, posthog_token="",
                           install_secrets={}, judge_keys={}, catalog_request=request)

    def test_switching_provider_updates_config_and_workflow_in_one_pull_request(self):
        result = self.make().post("/api/propose", {"repo": REPO, "config": GO_CONFIG})
        self.assertEqual((result["workflow"], result["warning"]), (True, None))
        files = self.github.put()
        self.assertEqual(json.loads(files[".codemurphy.json"]), GO_CONFIG)
        self.assertIn("secrets.OPENCODE_API_KEY", files[installer.WORKFLOW_PATH])
        [pull] = [b for m, p, b in self.github.writes if p.endswith("/pulls")]
        self.assertIn(installer.WORKFLOW_PATH, pull["body"])

    def test_an_old_release_or_a_missing_workflow_is_not_silent(self):
        with self.assertRaisesRegex(panel.PanelError, "v0.12.0"):
            self.make(FakeGitHub(tag="v0.11.0")).post("/api/propose", {"repo": REPO, "config": GO_CONFIG})
        self.assertEqual(self.github.writes, [])
        with self.assertRaisesRegex(panel.PanelError, "v0.12.0"):
            self.make(FakeGitHub(tag="v0.11.0")).post("/api/install/preview", {"options": {
                "repo": REPO, "primary": {"preset": "opencode-go"}}})
        result = self.make(FakeGitHub(workflow=None)).post("/api/propose", {"repo": REPO, "config": GO_CONFIG})
        self.assertFalse(result["workflow"])
        self.assertIn("opencode-api-key", result["warning"])

    def test_key_is_checked_sealed_and_never_returned(self):
        result = self.make().post("/api/secret", {"repo": REPO, "name": "OPENCODE_API_KEY", "value": f" {KEY} "})
        self.assertEqual(result, {"name": "OPENCODE_API_KEY", "warning": None})
        [(method, path, body)] = self.github.writes
        self.assertEqual((method, path), ("PUT", f"/repos/{REPO}/actions/secrets/OPENCODE_API_KEY"))
        self.assertEqual(sealedbox.seal_open(base64.b64decode(body["encrypted_value"]), SECRET), KEY.encode())

    def test_refused_key_is_not_stored_but_an_unreachable_list_only_warns(self):
        body = {"repo": REPO, "name": "OPENCODE_API_KEY", "value": KEY}
        with self.assertRaisesRegex(panel.PanelError, "401"):
            self.make(status=401).post("/api/secret", body)
        self.assertEqual(self.github.writes, [])
        for status in (403, 500):
            self.assertIn(str(status), self.make(status=status).post("/api/secret", body)["warning"])
            self.assertEqual(len(self.github.writes), 1)

    def test_only_provider_keys_of_allowed_repositories(self):
        for change in ({"name": "CODEMURPHY_APP_PRIVATE_KEY"}, {"name": "GITHUB_TOKEN"}, {"name": ["x"]}, {"repo": "evil/x"},
                       {"value": ""}, {"value": "abc\r\nHost: evil"}, {"value": 3}):
            with self.subTest(change=change), self.assertRaises(panel.PanelError):
                self.make().post("/api/secret", {"repo": REPO, "name": "OPENCODE_API_KEY", "value": KEY, **change})
            self.assertEqual(self.github.writes, [])

    def test_models_and_secret_status_endpoints(self):
        app = self.make()
        self.assertEqual(len(app.post("/api/models", {"provider": "opencode-go"})["models"]), 3)
        with self.assertRaises(panel.PanelError):
            app.post("/api/models", {"provider": ["x"]})
        self.assertEqual(app.get("/api/secret", {"repo": [REPO], "name": ["OPENCODE_API_KEY"]}),
                         {"secrets": {"OPENCODE_API_KEY": False}})


if __name__ == "__main__":
    unittest.main()
