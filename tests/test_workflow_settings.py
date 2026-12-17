"""workflow.review / workflow.runner: config validation, the settings action and the CLI skips."""
import base64
from contextlib import redirect_stdout
import importlib.util
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).parent))
from codemurphy.cli import main  # noqa: E402
from codemurphy.config import RUNNERS, WORKFLOW_REVIEW_MODES, ConfigError, load_config  # noqa: E402
from test_github import REPO, FakeGitHub, changed, compare_path, comparison, pull, PREFIX, BASE  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("read_settings", ROOT / "settings" / "read_settings.py")
read_settings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(read_settings)

MODEL = {"id": "main", "provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash-1017",
         "api_key_env": "OPENROUTER_API_KEY"}


class ConfigTests(unittest.TestCase):
    def test_defaults_keep_the_review_on_without_a_runner(self):
        config = load_config({"models": [MODEL]})
        self.assertEqual((config.workflow_review, config.workflow_runner), (True, None))

    def test_valid_and_invalid_values(self):
        config = load_config({"models": [MODEL], "workflow": {"review": False, "runner": "vps-review"}})
        self.assertEqual((config.workflow_review, config.workflow_runner), (False, "vps-review"))
        for bad in ({"review": 1}, {"runner": "ubuntu-latest"}, {"runner": None, "extra": 1}, "vps"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                load_config({"models": [MODEL], "workflow": bad})

    def test_settings_action_knows_exactly_the_config_runners(self):
        self.assertEqual(tuple(read_settings.RUNNER_LABELS), RUNNERS)


class SettingsReaderTests(unittest.TestCase):
    def test_outputs_for_each_runner_and_defaults(self):
        out, warnings = read_settings.settings({}, "github")
        self.assertEqual(out, {"runs-on": '"ubuntu-latest"', "runner": "github", "review": "true",
                               "publish": "false", "review-mode": "comment"})
        self.assertEqual(warnings, [])
        out, _ = read_settings.settings({"workflow": {"runner": "vps", "review": False}}, "github")
        self.assertEqual(json.loads(out["runs-on"]), ["self-hosted", "linux", "x64", "vps"])
        self.assertEqual(out["review"], "false")
        out, _ = read_settings.settings({}, "vps-review")
        self.assertEqual(json.loads(out["runs-on"]), ["self-hosted", "linux", "x64", "vps-review"])

    def test_publish_and_review_mode(self):
        out, warnings = read_settings.settings({"workflow": {"publish": True, "review_mode": "approve-reject"}},
                                               "github")
        self.assertEqual((out["publish"], out["review-mode"], warnings), ("true", "approve-reject", []))
        out, warnings = read_settings.settings({"workflow": {"publish": "yes", "review_mode": "merge"}}, "github")
        self.assertEqual((out["publish"], out["review-mode"], len(warnings)), ("false", "comment", 2))
        config = load_config({"models": [MODEL], "workflow": {"publish": True, "review_mode": "approve-reject"}})
        self.assertEqual((config.workflow_publish, config.workflow_review_mode), (True, "approve-reject"))
        for bad in ({"publish": 1}, {"review_mode": "approve"}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                load_config({"models": [MODEL], "workflow": bad})
        self.assertEqual(read_settings.REVIEW_MODES, WORKFLOW_REVIEW_MODES)

    def test_invalid_values_fall_back_with_a_warning(self):
        out, warnings = read_settings.settings({"workflow": {"runner": "attacker-box", "review": "no"}}, "github")
        self.assertEqual((out["runner"], out["review"]), ("github", "true"))
        self.assertEqual(len(warnings), 2)
        out, warnings = read_settings.settings({"workflow": ["vps"]}, "vps")
        self.assertEqual(out["runner"], "vps")
        self.assertEqual(len(warnings), 1)

    def run_main(self, reply, **env):
        calls = []

        def opener(request, timeout):
            calls.append(request)
            if isinstance(reply, Exception):
                raise reply
            return BytesIO(reply)

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder, "out")
            base = {"GITHUB_REPOSITORY": "acme/app", "CM_TRUSTED_BASE": "main", "CM_TOKEN": "ghs_x",
                    "GITHUB_OUTPUT": str(output), "CM_CONFIG": ".codemurphy.json", **env}
            with redirect_stdout(StringIO()):
                code = read_settings.main(base, opener)
            values = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
        return code, values, calls

    def test_reads_the_base_branch_config(self):
        doc = {"content": base64.b64encode(json.dumps({"workflow": {"runner": "vps"}}).encode()).decode()}
        code, values, calls = self.run_main(json.dumps(doc).encode())
        self.assertEqual((code, values["runner"], values["review"]), (0, "vps", "true"))
        self.assertTrue(calls[0].full_url.endswith("/repos/acme/app/contents/.codemurphy.json?ref=main"))
        self.assertEqual(calls[0].headers["Authorization"], "Bearer ghs_x")

    def test_missing_config_and_errors_use_the_default_runner(self):
        missing = HTTPError("u", 404, "Not Found", {}, None)
        code, values, _ = self.run_main(missing, CM_DEFAULT_RUNNER="vps")
        self.assertEqual((code, values["runner"]), (0, "vps"))
        code, values, _ = self.run_main(HTTPError("u", 500, "boom", {}, None))
        self.assertEqual((code, values["runner"]), (0, "github"))
        code, values, _ = self.run_main(b"x" * (read_settings.LIMIT + 10))
        self.assertEqual((code, values["runner"]), (0, "github"))

    def test_rejects_bad_inputs(self):
        self.assertEqual(self.run_main(b"{}", CM_DEFAULT_RUNNER="laptop")[0], 2)
        self.assertEqual(self.run_main(b"{}", CM_CONFIG="../secrets.json")[0], 2)

    def test_composite_action_runs_the_reader_isolated(self):
        action = YAML(typ="safe").load(ROOT / "settings" / "action.yml")
        [step] = action["runs"]["steps"]
        self.assertEqual(step["run"], 'python3 -I "$GITHUB_ACTION_PATH/read_settings.py"')
        self.assertEqual(set(action["outputs"]), {"runs-on", "runner", "review", "publish", "review-mode"})
        # The reader runs before any setup step, so it must stay on the standard library.
        result = subprocess.run([sys.executable, "-I", "-c",
                                 "import ast,sys; t=ast.parse(open(sys.argv[1]).read());"
                                 "print(sorted({(n.module if isinstance(n, ast.ImportFrom) else a.name).split('.')[0]"
                                 " for n in ast.walk(t) if isinstance(n,(ast.Import,ast.ImportFrom))"
                                 " for a in (n.names if isinstance(n, ast.Import) else [n])}))",
                                 str(ROOT / "settings" / "read_settings.py")], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), "['base64', 'json', 'os', 'sys', 'urllib']")


class CliSkipTests(unittest.TestCase):
    def run_cli(self, config, env):
        api = FakeGitHub({PREFIX: pull(), compare_path(BASE): comparison(BASE, [changed()]),
                          PREFIX + "/reviews?per_page=100&page=1": []})
        api.blob = lambda *args, **kwargs: json.dumps(config).encode()
        out, err = StringIO(), StringIO()
        with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture", **env}, clear=True), \
             patch("codemurphy.cli.GitHub", return_value=api), \
             patch("codemurphy.cli.run_review", side_effect=AssertionError("no model call expected")), \
             redirect_stdout(out), patch("sys.stderr", err):
            # The approve-reject fixtures of test_github pin the diff; the skips come before any review.
            code = main(["github", "--repo", REPO, "--pr", "5", "--use-base-config", "--trusted-base", "main",
                         "--review-mode", "approve-reject", "--format", "json"])
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_review_turned_off_in_the_settings_is_skipped(self):
        code, report, _ = self.run_cli({"models": [MODEL], "workflow": {"review": False}},
                                       {"OPENROUTER_API_KEY": "sk"})
        self.assertEqual(code, 0)
        self.assertIn("workflow.review", report["skipped"])

    def test_empty_key_skips_with_a_warning_in_actions(self):
        code, report, err = self.run_cli({"models": [MODEL]}, {"GITHUB_ACTIONS": "true", "OPENROUTER_API_KEY": " "})
        self.assertEqual(code, 0)
        self.assertIn("OPENROUTER_API_KEY secret is empty", report["skipped"])
        self.assertIn("::warning title=CodeMurphy::", err)

    def test_verifier_key_counts_and_keyless_models_do_not(self):
        local = {"id": "local", "model": "qwen", "base_url": "http://127.0.0.1:11434/v1", "api_key_env": None}
        verifier = {"id": "check", "provider": "anthropic", "model": "claude-x", "api_key_env": "ANTHROPIC_API_KEY"}
        config = {"models": [local, verifier], "primary": "local", "review": {"verify_with": "check"}}
        code, report, err = self.run_cli(config, {})
        self.assertIn("ANTHROPIC_API_KEY", report["skipped"])
        self.assertEqual(err, "")  # Outside GitHub Actions no annotation is printed.


if __name__ == "__main__":
    unittest.main()


class ExampleWorkflowTests(unittest.TestCase):
    def test_example_takes_publication_and_identity_from_settings_and_app(self):
        workflow = YAML(typ="safe").load(ROOT / "examples" / "github-review-settings.yml")
        outputs = workflow["jobs"]["settings"]["outputs"]
        self.assertEqual(outputs["publish"], "${{ steps.read.outputs.publish }}")
        self.assertEqual(outputs["review-mode"], "${{ steps.read.outputs.review-mode }}")
        steps = workflow["jobs"]["review"]["steps"]
        app, guard, review = steps[:3]
        self.assertIn("vars.CODEMURPHY_APP_CLIENT_ID != ''", app["if"])
        self.assertIn("steps.app.outputs.app-slug != 'codemurphy-review'", guard["if"])
        args = review["with"]
        self.assertEqual(args["github-token"], "${{ steps.app.outputs.token || github.token }}")
        self.assertEqual(args["publish"], "${{ needs.settings.outputs.publish }}")
        self.assertEqual(args["review-mode"], "${{ needs.settings.outputs.review-mode }}")
        self.assertEqual(args["publish-scope"], "primary")
        # The credential check never publishes.
        self.assertEqual(workflow["jobs"]["static"]["steps"][0]["with"]["publish"], "false")
