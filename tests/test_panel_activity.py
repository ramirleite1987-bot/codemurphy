"""Run history, grouped errors, ad hoc evaluation and the links that open a coding assistant."""
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import unittest
from unittest.mock import patch
import zipfile

from codemurphy import evaluator, panel, providers, runs
from codemurphy.http import RequestError
from codemurphy.panel_api import GitHubClient, PanelError
from codemurphy.providers import ModelError, Reply

REPO, WEB = "acme/payments", "acme/web"
A, B = "a" * 40, "b" * 40
NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
WEB_DIR = Path(panel.__file__).with_name("panel_web")
ASSISTANTS = WEB_DIR / "assistants.js"


def run(number, conclusion="success", day=20, **changes):
    return {"id": number, "event": "pull_request", "status": "completed", "conclusion": conclusion, "run_attempt": 1,
            "created_at": f"2026-12-{day:02}T10:00:00Z", "run_started_at": f"2026-12-{day:02}T10:00:00Z",
            "updated_at": f"2026-12-{day:02}T10:01:30Z", "head_sha": A, "head_branch": "feature", "pull_requests": [],
            "display_title": "CodeMurphy", "path": ".github/workflows/codemurphy.yml", **changes}


def note(message, level="failure", title=""):
    return {"message": message, "annotation_level": level, "title": title}


FINDING = {"path": "app.py", "line": 3, "severity": "high", "title": "Falha ao dividir", "detail": "x",
           "suggestion": "Cheque zero", "evidence": "return a / b"}
REPORT = {"schema": 1, "findings": [FINDING], "warnings": [],
          "source": {"kind": "github", "repo": REPO, "pr": 7, "base": B, "head": A}}
PATCH = [{"filename": "app.py", "patch": "@@ -1 +3 @@\n+return a / b"},
         {"filename": ".env", "patch": "+TOKEN=1"}, {"filename": "logo.png"}]


class FakeActions:
    def __init__(self, listed=(), notes=None, comments=(), reviews=(), report=None, location=None):
        self.listed, self.notes, self.comments, self.reviews = list(listed), notes or {}, list(comments), list(reviews)
        self.report, self.calls, self.fetched = report, [], []
        self.location = location or "https://x.blob.core.windows.net/signed"

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=None, limit=None):
        path = url.removeprefix("https://api.github.com")
        self.calls.append(path)
        assert method == "GET", method
        if path.startswith(f"/repos/{REPO}/actions/workflows/codemurphy.yml/runs?"):
            return {"total_count": len(self.listed), "workflow_runs": self.listed}
        if path.startswith(f"/repos/{REPO}/pulls?"):
            return [{"number": 7, "title": "Divide valores", "head": {"sha": A, "ref": "feature"}}]
        if path.startswith(f"/repos/{REPO}/pulls/7/"):
            return {"reviews": self.reviews, "comments": self.comments, "files": PATCH}[path.split("/")[6].split("?")[0]]
        if path.startswith(f"/repos/{REPO}/compare/{B}...{A}"):
            return {"files": PATCH}
        if path.startswith(f"/repos/{REPO}/actions/runs/"):
            rest = path.split("/runs/")[1].split("?")[0].split("/")
            number = int(rest[0])
            if len(rest) == 1:
                return next(r for r in self.listed if r["id"] == number)
            if rest[1] == "artifacts":
                return {"artifacts": [{"id": 5, "name": "codemurphy-pr-7-1", "expired": False}] if self.report else []}
            conclusion = next(r for r in self.listed if r["id"] == number)["conclusion"]
            if conclusion == "startup_failure":
                return {"jobs": []}
            return {"jobs": [{"id": number * 10, "name": "Model review", "conclusion": conclusion,
                              "steps": [{"name": "Review", "conclusion": conclusion}]},
                             {"id": 1, "name": "Other", "conclusion": "skipped", "steps": []}]}
        if path.startswith(f"/repos/{REPO}/check-runs/"):
            return self.notes.get(int(path.split("/")[5]) // 10, [])
        raise RequestError("HTTP 404", 404)

    def fetch(self, url, headers):
        self.fetched.append((url, headers))
        if url.startswith("https://api.github.com/"):
            return 302, self.location, b""
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr("review.json", json.dumps(self.report))
        return 200, None, raw.getvalue()


def app(github, metrics=None, judge=None, keys=None):
    settings = panel.load_settings({"repos": [REPO, WEB], "posthog": {"host": "https://us.posthog.com", "project_id": 1},
                                    "config_paths": {REPO: ".codemurphy.openrouter.json"}})
    return panel.Panel(settings, github=GitHubClient("ghs_panel", github, github.fetch), posthog_token="phx" if metrics else "",
                       metrics_request=metrics, judge=judge, judge_keys={"ANTHROPIC_API_KEY": "sk-panel"} if keys is None else keys,
                       install_secrets={})


def telemetry(name, columns, *rows):
    """PostHog answering one of the run queries; the other one is empty."""
    def request(url, *, body=None, **kwargs):
        wanted = ("AS detail" in body["query"]["query"]) == (name == "errors")
        return {"columns": columns, "results": [list(r) for r in rows] if wanted else []}
    return request


class HistoryTests(unittest.TestCase):
    def test_runs_come_from_github_newest_first_with_the_pull_request(self):
        github = FakeActions([run(1, day=19), run(2, "startup_failure"), run(3, None, day=21, status="in_progress")])
        history = runs.list_runs(GitHubClient("t", github), [REPO, WEB], 30, now=NOW)
        self.assertEqual([(r["id"], r["state"], r["pr"], r["title"]) for r in history["runs"]],
                         [(3, "running", 7, "Divide valores"), (2, "failed", 7, "Divide valores"), (1, "ok", 7, "Divide valores")])
        self.assertEqual((history["runs"][2]["seconds"], history["runs"][0]["seconds"]), (90, None))
        self.assertIn("created=%3E%3D2026-11-23", github.calls[0] + github.calls[1])
        self.assertEqual([(s["repo"], s["missing"]) for s in history["sources"]], [(REPO, False), (WEB, True)])

    def test_telemetry_enriches_a_run_and_adds_the_ones_github_did_not_list(self):
        columns = ["run_id", "repo", "pr", "timestamp", "publication", "model", "seconds", "usd", "findings", "outcome"]
        metrics = telemetry("runs", columns,
                            ["1", REPO, 7, "2026-12-20T10:01:00Z", "none", None, 1, 0, 0, "ok"],
                            ["1", REPO, 7, "2026-12-20T10:01:00Z", "posted", "gpt", 12.5, 0.02, 3, "ok"],
                            ["99", REPO, 8, "2026-12-22 10:00:00", "none", "gpt", 5, 0, 0, "incomplete"],
                            ["98", "other/repo", 8, "2026-12-22T10:00:00Z", "none", "gpt", 5, 0, 0, "ok"])
        data = app(FakeActions([run(1)]), metrics).get("/api/runs", {"repo": [REPO]})
        self.assertEqual([(r["id"], r["state"], r["at"]) for r in data["runs"]],
                         [(99, "failed", "2026-12-22T10:00:00Z"), (1, "ok", "2026-12-20T10:00:00Z")])
        self.assertEqual((data["runs"][1]["review"]["model"], data["runs"][1]["review"]["findings"]), ("gpt", 3))

    def test_a_posthog_failure_still_shows_the_github_history(self):
        def broken(*args, **kwargs):
            raise RequestError("HTTP 500", 500)
        data = app(FakeActions([run(1)]), broken).get("/api/runs", {"repo": [REPO]})
        self.assertEqual((len(data["runs"]), data["telemetry_error"]), (1, "PostHog HTTP 500"))

    def test_only_allowed_repositories_and_codemurphy_runs(self):
        github = FakeActions([run(1), run(2, path=".github/workflows/deploy.yml")])
        instance = app(github)
        for path, query in (("/api/runs", {"repo": ["x/y"]}), ("/api/errors", {"repo": ["x/y"]}),
                            ("/api/run", {"repo": ["x/y"], "id": ["1"]}), ("/api/run", {"repo": [REPO], "id": ["1/../2"]}),
                            ("/api/runs", {"days": ["500"]})):
            with self.subTest(path=path, query=query), self.assertRaises(PanelError):
                instance.get(path, query)
        self.assertEqual(github.calls, [])
        with self.assertRaisesRegex(PanelError, "not a CodeMurphy run"):
            instance.get("/api/run", {"repo": [REPO], "id": ["2"]})

    def test_run_detail_reads_the_report_without_sending_the_token_to_the_storage_host(self):
        github = FakeActions([run(1)], report=REPORT)
        data = app(github).get("/api/run", {"repo": [REPO], "id": ["1"]})
        self.assertEqual(data["report"]["findings"][0]["title"], "Falha ao dividir")
        self.assertIn("Authorization", github.fetched[0][1])
        self.assertNotIn("Authorization", github.fetched[1][1])

    def test_an_artifact_link_outside_github_storage_is_refused(self):
        for location in ("https://evil.example/x", "http://x.blob.core.windows.net/x", "https://blob.core.windows.net.evil.io/x"):
            github = FakeActions([run(1)], report=REPORT, location=location)
            with self.subTest(location=location), self.assertRaises(PanelError):
                GitHubClient("t", github, github.fetch).artifact_json(REPO, 5)
            self.assertEqual(len(github.fetched), 1)


class ErrorTests(unittest.TestCase):
    KEY = "main: {0}/{0} model requests failed (HTTP 401). The review is incomplete."

    def errors(self, github, metrics=None):
        return app(github, metrics).get("/api/errors", {"repo": [REPO]})

    def test_same_failure_is_one_error_with_cause_and_prompt(self):
        github = FakeActions([run(3, "failure", 22), run(2, "failure", 21), run(1)], notes={
            3: [note("Process completed with exit code 2."), note(self.KEY.format(3), "warning", "CodeMurphy"),
                note("Node 20 is deprecated", "warning")],
            2: [note(self.KEY.format(8), "warning", "CodeMurphy")]})
        [error] = self.errors(github)["errors"]
        self.assertEqual((error["kind"], error["count"], error["active"], error["step"]), ("key", 2, True, "Review"))
        self.assertEqual([r["id"] for r in error["runs"]], [3, 2])
        for part in (REPO, "gh run view 3", "--log-failed", ".codemurphy.openrouter.json", "HTTP 401", "PR: #7"):
            self.assertIn(part, error["prompt"])
        self.assertLessEqual(len(error["prompt"]), 5000)

    def test_different_http_codes_are_different_errors(self):
        self.assertNotEqual(runs.signature("x: 1/3 failed (HTTP 401)"), runs.signature("x: 1/3 failed (HTTP 429)"))
        self.assertEqual(runs.signature("job 12 at deadbeef1 took 30s"), runs.signature("job 9 at cafebabe2 took 4s"))

    def test_an_error_gone_from_the_latest_run_is_not_active(self):
        github = FakeActions([run(2, day=22), run(1, "startup_failure")])
        [error] = self.errors(github)["errors"]
        self.assertEqual((error["kind"], error["active"]), ("workflow", False))

    def test_a_later_skipped_run_shows_the_workflow_starts_again_but_not_that_a_review_works(self):
        for conclusion, active in (("startup_failure", False), ("failure", True)):
            github = FakeActions([run(2, "skipped", 22), run(1, conclusion)])
            [error] = self.errors(github)["errors"]
            with self.subTest(conclusion=conclusion):
                self.assertEqual(error["active"], active)
        self.assertIn("--log-failed", error["prompt"])

    def test_a_failure_without_annotations_names_the_step(self):
        [error] = self.errors(FakeActions([run(1, "failure")], notes={1: [note("Process completed with exit code 1.")]}))["errors"]
        self.assertIn("“Review” falhou (Process completed with exit code 1)", error["message"])

    def test_tolerated_model_errors_come_from_telemetry_once(self):
        columns = ["run_id", "repo", "pr", "timestamp", "model", "detail"]
        metrics = telemetry("errors", columns, ["1", REPO, 7, "2026-12-20T10:01:00Z", "gpt", '["HTTP 429"]'],
                            ["2", REPO, 7, "2026-12-21T10:01:00Z", "gpt", '["HTTP 401"]'])
        github = FakeActions([run(2, "failure", 21), run(1)], notes={2: [note(self.KEY.format(1), "warning", "CodeMurphy")]})
        found = self.errors(github, metrics)["errors"]
        self.assertEqual([(e["kind"], e["count"]) for e in found], [("key", 1), ("rate", 1)])

    def test_finished_runs_are_read_once(self):
        github = FakeActions([run(1, "failure")])
        instance = app(github)
        instance.get("/api/errors", {"repo": [REPO]})
        instance.get("/api/errors", {"repo": [REPO]})
        self.assertEqual(sum("/jobs" in call for call in github.calls), 1)

    def test_messages_lose_secrets_and_control_characters(self):
        text = runs.clean("bad\x1b[31m \u202e ghp_" + "a" * 36 + "\nnext " + "z" * 900)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\u202e", text)
        self.assertNotIn("ghp_", text)
        self.assertEqual(len(text), runs.MAX_MESSAGE)


def answer(items, missed=(), summary="Boa revisão."):
    return Reply(json.dumps({"items": items, "missed": list(missed), "summary": summary}), 100, 20, "judge-model")


GOOD = {"id": "F1", "verdict": "correct", "usefulness": 5, "severity": "ok", "reason": "Divide por zero."}


class EvaluationTests(unittest.TestCase):
    def judge(self, reply):
        self.seen = []

        def provider(model, system, data, timeout, *, schema=None, key=None):
            self.seen.append((model, json.loads(data), key))
            if isinstance(reply, Exception):
                raise reply
            return reply
        return provider

    def evaluate(self, github, reply, target=None, **judge):
        body = {"target": target or {"repo": REPO, "pr": 7, "run": None}, "judge": judge or {"preset": "anthropic-opus"}}
        return app(github, judge=self.judge(reply)).post("/api/evaluate", body)

    def test_a_kept_report_is_judged_against_its_own_diff(self):
        github = FakeActions([run(1)], report=REPORT)
        result = self.evaluate(github, answer([GOOD]), {"repo": REPO, "pr": 7, "run": 1})
        self.assertEqual((result["origin"], result["score"], result["judge"]), ("report", 100, "judge-model"))
        _, data, key = self.seen[0]
        self.assertEqual(key, "sk-panel")
        self.assertIn("return a / b", data["diff"])
        self.assertNotIn("TOKEN", data["diff"])
        self.assertEqual(data["omitted_files"], 2)
        self.assertNotIn("sk-panel", json.dumps(result))

    def test_published_comments_are_judged_with_their_replies(self):
        comments = [
            {"id": 1, "path": "app.py", "line": 3, "user": {"login": "codemurphy-review[bot]"}, "diff_hunk": "+return a / b",
             "body": "**Falha ao dividir** (high · correctness)\n\nx\n<!-- codemurphy-finding:" + "c" * 24 + " -->"},
            {"id": 2, "in_reply_to_id": 1, "user": {"login": "ana"}, "body": "corrigido"},
            {"id": 3, "path": "app.py", "user": {"login": "ana"}, "body": "comentário humano"}]
        result = self.evaluate(FakeActions(comments=comments), answer([{**GOOD, "verdict": "partial", "usefulness": 2}]))
        [item] = result["items"]
        self.assertEqual((item["title"], item["severity"], item["replies"]), ("Falha ao dividir", "high", ["corrigido"]))
        self.assertEqual(result["score"], 46)
        self.assertNotIn("<!--", item["text"])

    def test_a_pr_without_any_codemurphy_answer_is_explained(self):
        with self.assertRaisesRegex(PanelError, "Não achei resposta"):
            self.evaluate(FakeActions(), answer([]))
        self.assertEqual(self.seen, [])

    def test_pasted_text_does_not_need_github(self):
        github = FakeActions()
        result = self.evaluate(github, answer([GOOD]), {"text": "Este loop não termina", "diff": "+while True: pass"})
        self.assertEqual((result["origin"], result["repo"], github.calls), ("text", None, []))

    def test_invented_ids_and_verdicts_are_dropped(self):
        verdicts, missed, _ = evaluator.parse(answer(
            [GOOD, {**GOOD, "id": "F9"}, {**GOOD, "id": "F2", "verdict": "great"}, {**GOOD, "id": "F3", "usefulness": 99}],
            [{"path": "a", "line": "x", "title": "t", "reason": "r"}, "junk"]).content, {"F1", "F2", "F3"})
        self.assertEqual((set(verdicts), verdicts["F3"]["usefulness"], missed[0]["line"], len(missed)), ({"F1", "F3"}, 5, None, 1))
        self.assertIsNone(evaluator.score([{"verdict": "unverifiable", "usefulness": 5}]))
        for bad in ("", "no json", "[]", '{"items": 3}', "{" * 5000):
            with self.subTest(bad=bad[:10]), self.assertRaises(PanelError):
                evaluator.parse(bad, {"F1"})

    def test_a_typed_key_is_used_once_and_never_returned(self):
        with self.assertRaisesRegex(PanelError, "OPENAI_API_KEY"):
            self.evaluate(FakeActions(), answer([GOOD]), {"text": "x"}, preset="openai-mini")
        result = self.evaluate(FakeActions(), answer([GOOD]), {"text": "x"}, preset="openai-mini", key="sk-typed-key")
        self.assertEqual(self.seen[0][2], "sk-typed-key")
        self.assertNotIn("sk-typed-key", json.dumps(result))
        with self.assertRaisesRegex(PanelError, "inválidos"):
            self.evaluate(FakeActions(), answer([GOOD]), {"text": "x"}, preset="openai-mini", key="sk-a\r\nHost: evil")

    def test_the_given_key_replaces_the_environment(self):
        sent = {}

        def request(url, *, headers, **kwargs):
            sent.update(headers)
            return {"content": [{"type": "text", "text": "ok"}], "usage": {}, "stop_reason": "end_turn"}
        model = evaluator.judge_model({"preset": "anthropic-opus"})
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "from-env"}), patch("codemurphy.providers.json_request", request):
            providers.call(model, "s", "d", 5, key="from-panel")
            self.assertEqual(sent["x-api-key"], "from-panel")
            providers.call(model, "s", "d", 5)
            self.assertEqual(sent["x-api-key"], "from-env")

    def test_provider_errors_and_repository_limits(self):
        with self.assertRaisesRegex(PanelError, "HTTP 401"):
            self.evaluate(FakeActions(), ModelError("HTTP 401"), {"text": "x"})
        for target in ({"repo": "x/y", "pr": 1}, {"repo": REPO}, {"repo": REPO, "pr": -1}, {"text": " "}, None,
                       {"repo": REPO, "pr": True}):
            with self.subTest(target=target), self.assertRaises(PanelError):
                app(FakeActions(), judge=self.judge(answer([]))).post("/api/evaluate", {
                    "target": target, "judge": {"preset": "anthropic-opus"}})
        for judge in (None, {"provider": "other", "model": "m"}, {"provider": "openrouter", "model": ""}):
            with self.subTest(judge=judge), self.assertRaises(PanelError):
                evaluator.judge_model(judge)

    def test_one_evaluation_at_a_time_and_the_slot_is_released(self):
        started, release = threading.Event(), threading.Event()

        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return answer([GOOD])
        instance = app(FakeActions(), judge=slow)
        body = {"target": {"text": "x"}, "judge": {"preset": "anthropic-opus"}}
        thread = threading.Thread(target=instance.post, args=("/api/evaluate", body))
        thread.start()
        self.assertTrue(started.wait(5))
        with self.assertRaises(PanelError) as busy:
            instance.post("/api/evaluate", body)
        self.assertEqual(busy.exception.status, 409)
        release.set()
        thread.join(5)
        self.assertEqual(instance.post("/api/evaluate", body)["score"], 100)

    def test_every_judge_preset_is_a_valid_model(self):
        for name in evaluator.JUDGES:
            with self.subTest(name=name):
                self.assertGreaterEqual(evaluator.judge_model({"preset": name}).max_output_tokens, 16000)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AssistantLinkTests(unittest.TestCase):
    def js(self, expression):
        code = f"const a = require({json.dumps(str(ASSISTANTS))}); console.log(JSON.stringify({expression}))"
        return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=20).stdout)

    def open(self, tool, prompt, base=""):
        return self.js(f"a.openWith(a.ASSISTANTS.find(t => t.id === {json.dumps(tool)}), {json.dumps(prompt)}, "
                       f"{json.dumps(REPO)}, {json.dumps(base)})")

    def test_links_carry_the_whole_prompt(self):
        prompt = "Corrija é & isso?\n# fim"
        encoded = "Corrija%20%C3%A9%20%26%20isso%3F%0A%23%20fim"
        self.assertEqual(self.open("claude-code", prompt), {"href": f"claude-cli://open?repo=acme%2Fpayments&q={encoded}", "cut": False})
        self.assertEqual(self.open("codex", prompt)["href"],
                         f"codex://new?prompt={encoded}&originUrl=https%3A%2F%2Fgithub.com%2Facme%2Fpayments.git")
        self.assertEqual(self.open("cursor", prompt)["href"], f"cursor://anysphere.cursor-deeplink/prompt?text={encoded}")
        self.assertTrue(self.open("claude-desktop", prompt, "/w/")["href"].endswith("&folder=%2Fw%2Fpayments"))

    def test_long_prompts_fit_each_limit(self):
        self.assertTrue(self.open("claude-code", "x" * 6000)["cut"])
        long = self.open("cursor", "é" * 7000)
        self.assertTrue(long["cut"])
        self.assertLessEqual(len(long["href"]), 10000)
        self.assertTrue(self.open("claude-code", "😀" * 6000)["href"])

    def test_commands_quote_the_prompt_for_the_shell(self):
        prompt = "it's $(touch /tmp/pwned) `id`\n\"end\" \x1b[201~"
        for tool, start in (("gemini", "gemini -i "), ("antigravity", "agy -i "), ("opencode", "opencode --prompt ")):
            command = self.open(tool, prompt, "/my work")["command"]
            self.assertTrue(command.startswith("cd '/my work/payments' && " + start), command)
            self.assertNotIn("\x1b", command)
            quoted = command.split(" && " + start, 1)[1]
            shown = subprocess.run(["bash", "-c", "printf %s " + quoted], capture_output=True, text=True, check=True).stdout
            self.assertEqual(shown, prompt.replace("\x1b", " "))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageTests(unittest.TestCase):
    def js(self, expression):
        # One scope for the scripts, as on the page.
        source = "\n".join((WEB_DIR / name).read_text("utf-8") for name in ("activity.js", "app.js"))
        code = ("process.env.TZ = 'America/Sao_Paulo'; globalThis.document = { addEventListener() {} }; "
                f"require('vm').runInThisContext({json.dumps(source)}); "
                f"console.log(JSON.stringify(require('vm').runInThisContext({json.dumps(expression)})))")
        return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=20).stdout)

    def test_the_result_is_the_verdict_of_a_review_or_the_state_of_the_run(self):
        for state, publication, shown in (
                ("ok", "APPROVE", "Aprovado"), ("ok", "REQUEST_CHANGES", "Alterações solicitadas"), ("ok", "none", "Concluída"),
                ("ok", None, "Concluída"), ("ok", "failed", "Publicação falhou"), ("ok", "new-value", "Concluída"),
                ("failed", "APPROVE", "Falhou"), ("skipped", None, "Pulada"), ("new-state", None, "Falhou")):
            review = {"publication": publication} if publication else None
            with self.subTest(state=state, publication=publication):
                self.assertEqual(self.js(f"outcome({json.dumps({'state': state, 'review': review})})"), shown)

    def test_durations_never_show_sixty_seconds(self):
        self.assertEqual(self.js("[null, 0, 21.4, 59.7, 60.2, 80.1, 119.6, 125].map(duration)"),
                         ["—", "0 s", "21,4 s", "1 min", "1 min", "1 min 20 s", "2 min", "2 min 5 s"])

    def test_each_run_counts_once_on_its_local_day(self):
        sample = [{"state": "ok", "at": "2026-12-23T01:00:00Z"}, {"state": "failed", "at": "2026-12-23T12:00:00Z"},
                  {"state": "running", "at": "2026-12-23T12:00:00Z"}, {"state": "ok", "at": "2026-12-01T12:00:00Z"},
                  {"state": "ok", "at": None}]
        self.assertEqual(self.js(f"dailyCounts({json.dumps(sample)}, 2, new Date('2026-12-23T15:00:00Z'))"),
                         [["2026-12-21", {"ok": 0, "other": 0, "failed": 0}], ["2026-12-22", {"ok": 1, "other": 0, "failed": 0}],
                          ["2026-12-23", {"ok": 0, "other": 1, "failed": 1}]])


class MarkupTests(unittest.TestCase):
    def test_every_id_the_scripts_use_is_on_the_page(self):
        page = set(re.findall(r'\bid="([^"]+)"', (WEB_DIR / "index.html").read_text("utf-8")))
        used = {name for script in ("app.js", "activity.js")
                for name in re.findall(r'\$\("([^"]+)"\)', (WEB_DIR / script).read_text("utf-8"))}
        self.assertGreater(len(used), 50)
        self.assertEqual(used - page, set())


if __name__ == "__main__":
    unittest.main()
