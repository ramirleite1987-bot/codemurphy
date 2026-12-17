"""Exercise the publication workflow without a GitHub installation or model credentials."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ruamel.yaml import YAML

from codemurphy.cli import main
from codemurphy.config import load_config
from codemurphy.providers import Reply
from codemurphy.review import run_review
from codemurphy.telemetry import review_events
from test_github import BASE, HEAD, PREFIX, REPO, FakeGitHub, changed, compare_path, comparison, pull

ROOT = Path(__file__).resolve().parents[1]
PUBLISHER = "codemurphy[bot]"


class AppReviewTests(unittest.TestCase):
    def test_workflows_use_a_scoped_app_token_and_never_checkout_pr_code(self):
        for path in (".github/workflows/codemurphy.yml", "examples/github-review.yml"):
            with self.subTest(path=path):
                workflow = YAML(typ="safe").load(ROOT / path)
                # This repository is public, where GitHub blocks pull_request_target by default since 2026-12-02.
                trigger = "pull_request" if path.startswith(".github/") else "pull_request_target"
                self.assertEqual(set(workflow["on"]), {trigger})
                self.assertNotIn("write", workflow["permissions"].values())
                job = workflow["jobs"]["review"]
                self.assertIn("head.repo.full_name == github.repository", job["if"])
                steps = job["steps"]
                for step in steps:
                    if step.get("uses", "").startswith("actions/checkout@"):
                        self.assertEqual(step["with"]["ref"], "${{ github.event.pull_request.base.sha }}")
                        self.assertFalse(step["with"]["persist-credentials"])
                app, guard, review = steps[-3:]
                self.assertRegex(app["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$")
                self.assertEqual(app["with"]["permission-pull-requests"], "write")
                self.assertEqual(app["with"]["permission-contents"], "read")
                self.assertNotIn("owner", app["with"])
                self.assertIn("steps.app.outputs.app-slug != 'codemurphy-review'", guard["if"])
                self.assertIn("steps.app.outputs.token == ''", guard["if"])
                self.assertIn("exit 1", guard["run"])
                args = review["with"]
                self.assertEqual(args["github-token"], "${{ steps.app.outputs.token }}")
                self.assertEqual(args["publisher-login"], "${{ steps.app.outputs.app-slug }}[bot]")
                self.assertEqual((args["publish"], args["review-mode"], args["incremental"]),
                                 ("true", "approve-reject", "false"))
                if review["uses"] == "./":
                    config = load_config((ROOT / args["config-path"]).read_text())
                    self.assertTrue(config.verify_with)

    def test_composite_fails_closed_and_passes_snapshot_and_bot_login_to_cli(self):
        action = YAML(typ="safe").load(ROOT / "action.yml")
        script = next(step["run"] for step in action["runs"]["steps"] if step.get("id") == "review")
        with TemporaryDirectory() as folder:
            cli = Path(folder) / "capture"
            cli.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
            cli.chmod(0o700)
            env = dict(GITHUB_ACTION_PATH=str(ROOT), GITHUB_EVENT_NAME="pull_request_target",
                       GITHUB_REPOSITORY=REPO, GITHUB_OUTPUT=folder + "/outputs", RUNNER_TEMP=folder,
                       CM_HEAD=HEAD, CM_BASE=BASE, CM_PR="5", CM_PYTHON=str(cli),
                       CM_REVIEW_MODE="approve-reject", CM_PUBLISHER=PUBLISHER, CM_PUBLISH="true",
                       CM_INCREMENTAL="true", CM_STATIC="false", CM_ALLOW_FORKS="false", CM_SCOPE="primary",
                       CM_TRUSTED_BASE="main", CM_MODE="primary", CM_CONFIG=".codemurphy.json")
            for default, token in (("true", "workflow-token"), ("false", ""), ("false", "installation-token")):
                with self.subTest(default=default, has_token=bool(token)):
                    result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], capture_output=True,
                                            text=True, env={**env, "CODEMURPHY_GITHUB_TOKEN": token,
                                                            "CM_DEFAULT_TOKEN": default}, timeout=10)
                    if token:
                        self.assertNotIn(token, result.stdout + result.stderr)
                    if default == "true" or not token:
                        self.assertEqual(result.returncode, 2)
                        self.assertNotIn("--publish", result.stdout)
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        for flag in ("--publish", "--review-mode=approve-reject", "--publisher-login=" + PUBLISHER,
                                     "--expected-head=" + HEAD, "--expected-base=" + BASE):
                            self.assertIn(flag, result.stdout.splitlines())
                        self.assertNotIn("--incremental", result.stdout.splitlines())

    def test_composite_accepts_same_repository_pull_request_and_refuses_other_events(self):
        action = YAML(typ="safe").load(ROOT / "action.yml")
        script = next(step["run"] for step in action["runs"]["steps"] if step.get("id") == "review")
        with TemporaryDirectory() as folder:
            cli = Path(folder) / "capture"
            cli.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
            cli.chmod(0o700)
            env = dict(GITHUB_ACTION_PATH=str(ROOT), GITHUB_REPOSITORY=REPO, GITHUB_OUTPUT=folder + "/outputs",
                       RUNNER_TEMP=folder, CM_HEAD=HEAD, CM_BASE=BASE, CM_PR="5", CM_PYTHON=str(cli),
                       CM_REVIEW_MODE="comment", CM_PUBLISH="false", CM_INCREMENTAL="false", CM_STATIC="true",
                       CM_SCOPE="primary", CM_TRUSTED_BASE="main", CM_MODE="primary", CM_CONFIG=".codemurphy.json",
                       CM_DEFAULT_TOKEN="true", CODEMURPHY_GITHUB_TOKEN="t", PATH="/usr/bin:/bin")
            cases = (("pull_request_target", "false", 0), ("pull_request_target", "true", 0),
                     ("pull_request", "false", 0), ("pull_request", "true", 2),
                     ("push", "false", 2), ("workflow_dispatch", "false", 2))
            for event, forks, expected in cases:
                with self.subTest(event=event, allow_forks=forks):
                    result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], capture_output=True, text=True,
                                            env={**env, "GITHUB_EVENT_NAME": event, "CM_ALLOW_FORKS": forks},
                                            timeout=10)
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                    if expected == 0:
                        self.assertIn("--static-only", result.stdout.splitlines())

    def test_formal_review_posts_one_decision_and_reports_only_new_verdict(self):
        config = json.loads((ROOT / "examples/self-review.json").read_text())
        config["review"]["verify_paths"] = ["unrelated/**"]
        config.pop("context")
        for proposal, event in ((False, "APPROVE"), (True, "REQUEST_CHANGES")):
            with self.subTest(event=event):
                api = FakeGitHub({PREFIX: pull(), compare_path(BASE): comparison(BASE, [changed()]),
                                  PREFIX + "/reviews?per_page=100&page=1": []})
                api.blob = lambda *args, **kwargs: json.dumps(config).encode()

                def provider(model, system, data, timeout):
                    if model.id == "verifier":
                        [candidate] = json.loads(data)["candidates"]
                        self.assertEqual(candidate["replacement"], "test = False")
                        return Reply(json.dumps({"confirmed": [{"id": candidate["id"], "approve_replacement": True}]}),
                                     4, 1)
                    item = {"anchor_id": "D1", "severity": "high", "category": "correctness",
                            "confidence": .95, "title": "Modo de teste ativo em produção",
                            "trigger": "Ao iniciar em produção.", "impact": "O modo de teste fica ativo.",
                            "before_behavior": "O ambiente controlava o modo.",
                            "replacement": "test = False",
                            "suggestion": "Leia a configuração.", "verification": "Teste em produção simulada."}
                    return Reply(json.dumps({"findings": [item] if proposal else []}), 10, 4)

                def run(*args, **kwargs):
                    return run_review(*args, provider=provider, **kwargs)

                out = StringIO()
                with patch.dict("os.environ", {"CODEMURPHY_GITHUB_TOKEN": "fixture", "OPENAI_API_KEY": "fixture", "ANTHROPIC_API_KEY": "fixture"}, clear=True), \
                     patch("codemurphy.cli.GitHub", return_value=api), \
                     patch("codemurphy.cli.run_review", side_effect=run), redirect_stdout(out):
                    code = main(["github", "--repo", REPO, "--pr", "5", "--use-base-config",
                                 "--trusted-base", "main", "--publish", "--publisher-login", PUBLISHER,
                                 "--review-mode", "approve-reject", "--format", "json"])
                self.assertEqual(code, 0)
                report = json.loads(out.getvalue())
                self.assertEqual(report["verification"]["checked"], int(proposal))
                [(url, review)] = [(p, b) for p, b in api.calls if b is not None]
                self.assertEqual((url, review["event"], review["commit_id"]), (PREFIX + "/reviews", event, HEAD))
                self.assertIn("CodeMurphy · " + ("Alterações solicitadas" if proposal else "Aprovado"), review["body"])
                self.assertNotIn("Tokens", review["body"])
                self.assertEqual(len(review["comments"]), int(proposal))
                if proposal:
                    self.assertIn("Leia a configuração", review["comments"][0]["body"])
                    self.assertIn("```suggestion\ntest = False\n```", review["comments"][0]["body"])
                for status, expected in ((report["publication"], event), ("already-posted (" + event + ")", None),
                                         ("withheld", None), ("failed", None)):
                    data = review_events({**report, "publication": status}, command="github", exit_code=code,
                                         duration_ms=10, environ={})
                    self.assertEqual(data[0]["properties"]["review_verdict"], expected)
