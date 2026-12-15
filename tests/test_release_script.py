"""Tests for scripts/release.py (tags and GitHub releases)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_script", ROOT / "scripts" / "release.py")
release = importlib.util.module_from_spec(SPEC)
sys.modules["release_script"] = release
SPEC.loader.exec_module(release)


class VersionParsingTests(unittest.TestCase):
    def test_pyproject_version_reads_only_project_table(self):
        text = '[tool.x]\nversion = "9.9.9"\n\n[project]\nname = "codemurphy"\nversion = "0.9.0"\n'
        self.assertEqual(release.pyproject_version(text), "0.9.0")

    def test_pyproject_without_version(self):
        self.assertIsNone(release.pyproject_version('[project]\nname = "x"\n'))

    def test_init_version(self):
        self.assertEqual(release.init_version('__version__ = "1.2.3"\n'), "1.2.3")

    def test_parse_version_rejects_prerelease(self):
        with self.assertRaises(release.ReleaseError):
            release.parse_version("1.0.0-rc1")
        self.assertEqual(release.parse_version("0.10.2"), (0, 10, 2))

    def test_repo_versions_are_consistent(self):
        project = (ROOT / "pyproject.toml").read_text()
        package = (ROOT / "codemurphy" / "__init__.py").read_text()
        self.assertEqual(release.pyproject_version(project), release.init_version(package))


class FirstCommitsTests(unittest.TestCase):
    def test_keeps_first_commit_and_sorts_semantically(self):
        history = [("a", "0.9.0"), ("b", "0.9.0"), ("c", "0.10.0"), ("d", None), ("e", "0.9.0"), ("f", "bad")]
        self.assertEqual(
            release.first_commits_per_version(history),
            [("0.9.0", "a"), ("0.10.0", "c")],
        )


class PlanTests(unittest.TestCase):
    versions = [("0.6.1", "s1"), ("0.6.2", "s2"), ("0.9.0", "s3")]

    def test_backfills_missing_tags_and_releases(self):
        actions = release.plan(self.versions, {"v0.6.1": "s1"}, {"v0.6.1"})
        self.assertEqual([a.tag for a in actions], ["v0.6.2", "v0.9.0"])
        self.assertTrue(all(a.create_tag and a.create_release for a in actions))
        self.assertEqual([a.latest for a in actions], [False, True])
        self.assertEqual(actions[0].previous_tag, "v0.6.1")
        self.assertEqual(actions[1].previous_tag, "v0.6.2")

    def test_nothing_to_do_when_everything_exists(self):
        tags = {"v0.6.1": "s1", "v0.6.2": "s2", "v0.9.0": "s3"}
        self.assertEqual(release.plan(self.versions, tags, set(tags)), [])
        self.assertIn("Nada a fazer", release.summary([]))

    def test_release_only_for_existing_tag(self):
        tags = {"v0.6.1": "s1", "v0.6.2": "s2", "v0.9.0": "s3"}
        actions = release.plan(self.versions, tags, {"v0.6.1", "v0.6.2"})
        self.assertEqual(len(actions), 1)
        self.assertFalse(actions[0].create_tag)
        self.assertTrue(actions[0].create_release)

    def test_never_moves_a_tag_on_another_commit(self):
        actions = release.plan(self.versions, {"v0.6.1": "s1", "v0.6.2": "other"}, {"v0.6.1", "v0.6.2"}, only_version="0.6.2")
        self.assertEqual(len(actions), 1)
        self.assertFalse(actions[0].create_tag)
        self.assertEqual(actions[0].sha, "other")
        self.assertIn("não é movida", actions[0].warnings[0])

    def test_only_head(self):
        actions = release.plan(self.versions, {}, set(), only_version="0.9.0")
        self.assertEqual([a.tag for a in actions], ["v0.9.0"])
        self.assertEqual(actions[0].previous_tag, "v0.6.2")


class ReleaseNotesTests(unittest.TestCase):
    def test_strips_trailers_and_links_compare(self):
        message = "feat: x (0.9.0) (#16)\n\nBody line.\n\nCo-Authored-By: A <a@b>\nClaude-Session: https://x\n"
        notes = release.release_notes(message, "v0.8.0", "v0.9.0", "o/r")
        self.assertTrue(notes.startswith("## feat: x (0.9.0) (#16)"))
        self.assertIn("Body line.", notes)
        self.assertNotIn("Co-Authored-By", notes)
        self.assertNotIn("Claude-Session", notes)
        self.assertIn("https://github.com/o/r/compare/v0.8.0...v0.9.0", notes)

    def test_first_release_has_no_compare_link(self):
        self.assertNotIn("compare", release.release_notes("chore: init", None, "v0.1.0", "o/r"))


class FakeGitHub(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.endswith("/git/matching-refs/tags/v"):
            refs = [{"ref": f"refs/tags/{t}", "object": {"sha": s, "type": "commit"}} for t, s in self.state["tags"].items()]
            return self._send(200, refs)
        if path.endswith("/releases"):
            return self._send(200, [{"tag_name": r["tag_name"]} for r in self.state["releases"]])
        self._send(404, {"message": "Not Found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer test-token"
        path = self.path
        if path.endswith("/git/tags"):
            self.state["tag_objects"][f"obj-{body['tag']}"] = body
            return self._send(201, {"sha": f"obj-{body['tag']}"})
        if path.endswith("/git/refs"):
            obj = self.state["tag_objects"][body["sha"]]
            self.state["tags"][body["ref"].removeprefix("refs/tags/")] = obj["object"]
            return self._send(201, {"ref": body["ref"]})
        if path.endswith("/releases"):
            if body["tag_name"] in self.state.get("forbidden", ()):
                return self._send(403, {"message": "Resource not accessible by integration"})
            self.state["releases"].append(body)
            return self._send(201, {"html_url": f"https://example/{body['tag_name']}"})
        self._send(404, {"message": "Not Found"})


class EndToEndTests(unittest.TestCase):
    """Temporary git repo + fake GitHub API: backfill, then idempotent rerun."""

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit_version(self, version, message):
        (Path(self.repo) / "pyproject.toml").write_text(f'[project]\nname = "codemurphy"\nversion = "{version}"\n')
        (Path(self.repo) / "codemurphy").mkdir(exist_ok=True)
        (Path(self.repo) / "codemurphy" / "__init__.py").write_text(f'__version__ = "{version}"\n')
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.s1 = self.commit_version("0.1.0", "chore: 0.1.0")
        (Path(self.repo) / "README.md").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs: readme")
        self.s2 = self.commit_version("0.2.0", "feat: two (0.2.0)\n\nNotes here.\n\nCo-Authored-By: X <x@y>")

        FakeGitHub.state = {"tags": {"v0.1.0": self.s1}, "releases": [], "tag_objects": {}}
        self.server = HTTPServer(("127.0.0.1", 0), FakeGitHub)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.env = {
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_TOKEN": "test-token",
            "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}",
        }
        self.old_cwd = os.getcwd()
        self.old_env = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self.old_cwd)
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def run_main(self, *args):
        out = StringIO()
        with redirect_stdout(out):
            code = release.main(list(args))
        return code, out.getvalue()

    def test_plan_changes_nothing(self):
        code, out = self.run_main("plan")
        self.assertEqual(code, 0)
        self.assertIn("v0.2.0", out)
        self.assertEqual(FakeGitHub.state["releases"], [])
        self.assertNotIn("v0.2.0", FakeGitHub.state["tags"])

    def test_apply_backfills_then_is_idempotent(self):
        code, out = self.run_main("apply")
        self.assertEqual(code, 0, out)
        state = FakeGitHub.state
        self.assertEqual(state["tags"]["v0.2.0"], self.s2)
        self.assertEqual(state["tags"]["v0.1.0"], self.s1)
        releases = {r["tag_name"]: r for r in state["releases"]}
        self.assertEqual(set(releases), {"v0.1.0", "v0.2.0"})
        self.assertEqual(releases["v0.2.0"]["make_latest"], "true")
        self.assertEqual(releases["v0.1.0"]["make_latest"], "false")
        self.assertIn("Notes here.", releases["v0.2.0"]["body"])
        self.assertNotIn("Co-Authored-By", releases["v0.2.0"]["body"])

        code, out = self.run_main("apply")
        self.assertEqual(code, 0)
        self.assertIn("Nada a fazer", out)
        self.assertEqual(len(state["releases"]), 2)

    def test_existing_tag_release_sends_no_target(self):
        code, _ = self.run_main("apply")
        self.assertEqual(code, 0)
        releases = {r["tag_name"]: r for r in FakeGitHub.state["releases"]}
        self.assertNotIn("target_commitish", releases["v0.1.0"])
        self.assertEqual(releases["v0.2.0"]["target_commitish"], self.s2)

    def test_one_failing_release_does_not_stop_the_others(self):
        FakeGitHub.state["forbidden"] = {"v0.1.0"}
        code, out = self.run_main("apply")
        self.assertEqual(code, 1)
        self.assertIn("v0.2.0", FakeGitHub.state["tags"])
        self.assertEqual([r["tag_name"] for r in FakeGitHub.state["releases"]], ["v0.2.0"])
        self.assertIn("403", out)

    def test_version_mismatch_fails(self):
        (Path(self.repo) / "codemurphy" / "__init__.py").write_text('__version__ = "0.3.0"\n')
        self.git("commit", "-q", "-am", "bad")
        code, _ = self.run_main("apply")
        self.assertEqual(code, 1)
        self.assertEqual(FakeGitHub.state["releases"], [])


if __name__ == "__main__":
    unittest.main()
