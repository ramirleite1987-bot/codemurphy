from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from codemurphy.config import load_config
from codemurphy.context import MAX_CONTEXT_BYTES, MAX_EXCERPT_SOURCE_BYTES, local_refs
from codemurphy.github import GitHub, GitHubError, github_refs

BASE = "a" * 40
BIG = ("filler line\n" * (MAX_CONTEXT_BYTES // 12 + 10) + "## Firm isolation\nEvery query runs in withFirm.\n").encode()


def config():
    return load_config({"context": {"files": ["AGENTS.md", "CONTEXT.md"], "excerpts": [
        {"path": "CONTEXT.md", "anchor": "## Firm isolation", "lines": 2, "applies_to": ["packages/**"]}]}})


class HostedSizeTests(unittest.TestCase):
    def blob_api(self, files):
        calls = []

        def blob(repo, commit, path, limit=MAX_CONTEXT_BYTES):
            calls.append((path, limit))
            raw = files.get(path)
            if raw is None:
                raise GitHubError("missing", 404)
            if len(raw) > limit:
                raise GitHubError("Context file exceeds its size limit", 413)
            return raw
        return SimpleNamespace(blob=blob), calls

    def test_an_oversized_file_is_left_out_with_a_warning(self):
        api, _ = self.blob_api({"AGENTS.md": b"rules", "CONTEXT.md": BIG})
        refs, warnings = github_refs(api, None, SimpleNamespace(repo="o/r", base=BASE), config())
        self.assertEqual([r.path for r in refs], ["AGENTS.md", "CONTEXT.md"])
        self.assertEqual(refs[1].text, "## Firm isolation\nEvery query runs in withFirm.")
        self.assertEqual(len(warnings), 1)
        self.assertIn("CONTEXT.md", warnings[0])
        self.assertIn(str(MAX_CONTEXT_BYTES), warnings[0])

    def test_excerpts_read_with_the_larger_source_limit(self):
        api, calls = self.blob_api({"AGENTS.md": b"rules", "CONTEXT.md": BIG})
        github_refs(api, None, SimpleNamespace(repo="o/r", base=BASE), config())
        self.assertIn(("CONTEXT.md", MAX_EXCERPT_SOURCE_BYTES), calls)
        self.assertIn(("CONTEXT.md", MAX_CONTEXT_BYTES), calls)

    def test_other_errors_still_stop_the_review(self):
        def blob(repo, commit, path, limit=MAX_CONTEXT_BYTES):
            raise GitHubError("server", 500)
        with self.assertRaises(GitHubError):
            github_refs(SimpleNamespace(blob=blob), None, SimpleNamespace(repo="o/r", base=BASE), config())


class BlobSizeStatusTests(unittest.TestCase):
    def test_the_size_refusal_carries_413(self):
        tree = "c" * 40

        class Fake(GitHub):
            def request(self, path, body=None):
                if path.endswith(f"/commits/{BASE}"):
                    return {"sha": BASE, "tree": {"sha": tree}}
                return {"tree": [{"path": "CONTEXT.md", "type": "blob", "mode": "100644", "sha": "d" * 40,
                                  "size": MAX_CONTEXT_BYTES + 1}]}
        with self.assertRaises(GitHubError) as caught:
            Fake("t").blob("o/r", BASE, "CONTEXT.md")
        self.assertEqual(caught.exception.status, 413)


class LocalSizeTests(unittest.TestCase):
    def test_local_review_leaves_out_the_big_file_and_keeps_its_excerpt(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def git(*args):
                return subprocess.check_output(["git", "-C", temp, *args], text=True).strip()
            git("init", "-q")
            (root / "AGENTS.md").write_text("rules")
            (root / "CONTEXT.md").write_bytes(BIG)
            git("add", ".")
            git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "base")
            refs, warnings = local_refs(config(), root, git("rev-parse", "HEAD"))
        self.assertEqual([r.path for r in refs], ["AGENTS.md", "CONTEXT.md"])
        self.assertEqual(refs[1].start_line, BIG.decode().split("\n").index("## Firm isolation") + 1)
        self.assertEqual(len(warnings), 1)
