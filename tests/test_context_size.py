import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codemurphy import context
from codemurphy.config import load_config
from codemurphy.context import (MAX_CONTEXT_BYTES, MAX_EXCERPT_SOURCE_BYTES, Reference,
                                local_refs, project_excerpts, select_refs)
from codemurphy.diff import parse_patch
from codemurphy.github import GitHub, GitHubError, github_refs
from codemurphy.providers import Reply
from codemurphy.review import run_review

BASE = "a" * 40
BIG = ("filler line\n" * (MAX_CONTEXT_BYTES // 12 + 10) + "## Firm isolation\nEvery query runs in withFirm.\n").encode()


def config():
    return load_config({"context": {"files": ["AGENTS.md", "CONTEXT.md"], "excerpts": [
        {"path": "CONTEXT.md", "anchor": "## Firm isolation", "lines": 2, "applies_to": ["packages/**"]}]}})


class ContextReuseTests(unittest.TestCase):
    def test_interleaved_excerpts_process_each_source_once_in_config_order(self):
        cfg = load_config({"context": {"excerpts": [
            {"path": path, "anchor": anchor, "lines": 1, "applies_to": [pattern]}
            for path, anchor, pattern in [
                ("a.md", "alpha", "a/**"), ("b.md", "beta", "b/**"), ("a.md", "gamma", "c/**"),
                ("b.md", "missing", "b/**"), ("a.md", "missing", "a/**")]]}})
        docs = {"a.md": b"alpha\ngamma", "b.md": b"beta"}
        with patch.object(context, "reference", wraps=context.reference) as prepare:
            refs, warnings = project_excerpts(cfg, "o/r", BASE, docs.get)
        self.assertEqual(prepare.call_count, 2)
        self.assertEqual([(r.id, r.start_line, r.text, r.applies_to) for r in refs], [
            ("project:excerpt:01", 1, "alpha", ("a/**",)),
            ("project:excerpt:02", 1, "beta", ("b/**",)),
            ("project:excerpt:03", 2, "gamma", ("c/**",))])
        self.assertIn("excerpt 4", warnings[0])
        self.assertIn("excerpt 5", warnings[1])

    def test_rankings_change_per_batch_without_retokenizing_references(self):
        cfg = load_config({"models": [{"id": "m", "model": "fixture", "api_key_env": None}],
                           "review": {"chunk_chars": 256}})
        refs = [Reference("doc", "o/r", BASE, "rules.md", "alpha\n" + "line\n" * 42 + "beta")]
        files = [parse_patch("api.py", "@@ -0,0 +1,2 @@\n+" + "alpha " * 30 + "\n+" + "beta " * 30)]
        with patch.object(context, "_terms", wraps=context._terms) as terms:
            report = run_review(cfg, files, refs, provider=lambda *args: Reply('{"findings":[]}', 1, 1))
        self.assertEqual([b["references"][0]["start_line"] for b in report["context_trace"]], [1, 33])
        self.assertEqual(sum("alpha\n" in c.args[0] for c in terms.call_args_list), 1)

    def test_smaller_window_fits_exact_budget_when_best_match_does_not(self):
        batch = parse_patch("a.py", "@@ -0,0 +1 @@\n+alpha").lines
        ref = Reference("doc", "o/r", BASE, "docs.md", "alpha\n" * 32 + "tail")
        tail = Reference("doc", "o/r", BASE, "docs.md", "tail", start_line=33)
        for numbered in (False, True):
            cost = len(json.dumps(tail.payload(numbered=numbered), separators=(",", ":"))) + 1
            self.assertEqual(select_refs([ref], batch, cost, numbered=numbered), (tail,))
            self.assertEqual(select_refs([ref], batch, cost - 1, numbered=numbered), ())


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
