import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codemurphy.config import ConfigError, load_config
from codemurphy.context import Reference, local_refs, select_refs
from codemurphy.diff import parse_patch
from codemurphy.github import GitHubError, github_refs
from codemurphy.providers import Reply
from codemurphy.review import run_review


BASE = "d" * 40
FILES = {
    "ledger.py": b"def commission(total):\n    return total // 2\n",
    "checkout.py": b"def close(total):\n    return commission(total)\n",
    "test_ledger.py": b"def test_payment():\n    assert commission(6) == 3\n",
    "money.py": b"# helper\ndef round_cents(amount):\n    return round(amount, 2)\n",
    "other.py": b"def unrelated():\n    return 42\n",
}


def config(files=FILES, **review):
    return load_config({"models": [{"id": "m", "model": "test"}], "review": review,
                        "context": {"python_files": list(files)}})


class PythonContextTests(unittest.TestCase):
    def setUp(self):
        self.file = parse_patch("ledger.py", "@@ -2 +2 @@\n-    return total // 2\n+    return round_cents(total)")

    def test_local_and_hosted_find_the_same_helpers_callers_and_tests(self):
        cfg = config()
        calls = []

        def blob(repo, base, path, limit):
            calls.append((repo, base, path))
            return FILES[path]

        with patch("codemurphy.context.blob_at", side_effect=blob):
            local, warnings = local_refs(cfg, ".", BASE)
        self.assertEqual(warnings, [])
        remote, warnings = github_refs(SimpleNamespace(blob=blob), None,
                                       SimpleNamespace(repo="o/r", base=BASE), cfg)
        self.assertEqual(warnings, [])
        self.assertEqual(calls, [(repo, BASE, path) for repo in (".", "o/r") for path in FILES])
        for refs in (local, remote):
            selected = select_refs(refs, self.file.lines, 8000)
            self.assertEqual({ref.path for ref in selected}, {"checkout.py", "money.py", "test_ledger.py"})
            self.assertTrue(all(ref.applies_to == ("ledger.py",) and ref.commit == BASE for ref in selected))
            helper = next(ref for ref in selected if ref.path == "money.py")
            self.assertEqual(helper.start_line, 2)
            self.assertEqual(select_refs(refs, self.file.lines, 10), ())
            explicit = Reference("project:1", "project", BASE, "policy.md", "policy")
            self.assertEqual(select_refs([*refs, explicit], self.file.lines, 200), (explicit,))

    def test_scoped_citations_and_scrubbing(self):
        token = "ghp_" + "Ab12" * 10
        cfg = config(["money.py"])
        raw = FILES["money.py"].replace(b"    return", f"    key = '{token}'\n    return".encode())
        with patch("codemurphy.context.blob_at", return_value=raw):
            refs, _ = local_refs(cfg, ".", BASE)

        def provider(model, system, data, timeout):
            self.assertNotIn(token, data)
            [ref] = json.loads(data)["context"]
            self.assertIn("[REDACTED]", ref["text"])
            item = {"path": "other.py", "line": 1, "side": "RIGHT", "quote": "unrelated()",
                    "category": "correctness", "severity": "medium", "confidence": .9, "title": "Test",
                    "detail": "Test", "suggestion": "Test",
                    "citations": [{"id": ref["id"], "line": 2, "quote": "def round_cents(amount):"}]}
            return Reply(json.dumps({"findings": [item]}), 2, 1)

        report = run_review(cfg, [self.file, parse_patch("other.py", "@@ -0,0 +1 @@\n+unrelated()")],
                            refs, provider=provider)
        self.assertEqual(report["models"]["m"]["rejected_reasons"], {"context_scope_mismatch": 1})
        self.assertEqual(report["context_trace"][0]["references"][0]["path"], "money.py")

    def test_generic_method_names_do_not_match_and_only_three_windows_fit(self):
        paths = [f"helper{i}.py" for i in range(5)]
        def source(repo, base, path, limit):
            name = path.removesuffix(".py")
            return f"class Client:\n    def run(self): pass\n\ndef close(): pass\ndef {name}(): pass".encode()
        with patch("codemurphy.context.blob_at", side_effect=source):
            refs, _ = local_refs(config(paths), ".", BASE)
        unrelated = parse_patch("x.py", "@@ -0,0 +1,4 @@\n+client.run()\n+other.helper1()\n+# helper2()\n+close()")
        self.assertEqual(select_refs(refs, unrelated.lines, 8000), ())
        calls = parse_patch("x.py", "@@ -0,0 +1 @@\n+" + ", ".join(f"helper{i}()" for i in range(5)))
        self.assertEqual([ref.path for ref in select_refs(refs, calls.lines, 8000)], paths[:3])

    def test_github_uses_the_pinned_diff_base_for_line_matching(self):
        merge = "a" * 40
        def blob(repo, base, path, limit):
            self.assertEqual(base, merge)
            return FILES[path]
        pull = SimpleNamespace(repo="o/r", base=BASE, diff_base=merge)
        refs, _ = github_refs(SimpleNamespace(blob=blob), None, pull, config())
        inserted = parse_patch("ledger.py", "@@ -1,0 +2 @@\n+    total += 1")
        chosen = select_refs(refs, inserted.lines, 8000)
        self.assertEqual({item.path for item in chosen}, {"checkout.py", "test_ledger.py"})
        self.assertTrue(all(item.commit == merge for item in chosen))

    def test_missing_invalid_excluded_and_disabled_sources(self):
        def blob(repo, commit, path, limit):
            if path == "missing.py":
                raise GitHubError("missing", 404)
            if path == "large.py":
                raise GitHubError("large", 413)
            self.assertEqual(path, "broken.py")
            return b"def invalid("

        cfg = config(["missing.py", "broken.py", "large.py", "skip.py"], exclude=["skip.py"])
        refs, warnings = github_refs(SimpleNamespace(blob=blob), None, SimpleNamespace(repo="o/r", base=BASE), cfg)
        self.assertEqual(refs, [])
        self.assertEqual(len(warnings), 3)
        with patch("codemurphy.context.blob_at") as read:
            self.assertEqual(local_refs(config(max_context_chars=0), ".", BASE), ([], []))
            docs = [parse_patch("README.md", "@@ -0,0 +1 @@\n+commission(3)")]
            self.assertEqual(local_refs(config(), ".", BASE, files=docs), ([], []))
            self.assertEqual(github_refs(SimpleNamespace(), None, SimpleNamespace(repo="o/r", base=BASE),
                                         config(), files=docs), ([], []))
            read.assert_not_called()
        for files in ([".env"], ["../other.py"], ["x.js"], ["*.py"], [f"{i}.py" for i in range(13)]):
            with self.subTest(files=files), self.assertRaises(ConfigError):
                config(files)
