"""review.verify_files "repository": the verifier also gets the lines of unchanged files that use a finding's names."""
from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from codemurphy.config import ConfigError, load_config
from codemurphy.diff import from_unified
from codemurphy.explore import SEARCHED_FILE_BYTES, Repository, Session, ToolError, github_repository
from codemurphy.gitlocal import GitError, snapshot
from codemurphy.review import run_review

from test_explore import Project, run_git
from test_review_stages import answer, config, finding
import test_verify_files

RULE = "export const saveDraft = (input) => store(input);"
CALL = "export const post = (body) => saveDraft(body);"
NEVER = finding("src/draft.ts", 1, RULE, title="saveDraft is never called", detail="No line calls `saveDraft` or `dropDraft`.")


class SearchTests(Project):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        run_git(cls.root, "config", "uploadpack.allowFilter", "true")
        cls.write({"src/draft.ts": "", "src/api/route.ts": f"import {{ saveDraft }} from '../draft';\n// saveDraft(x)\n{CALL}\n",
                   "src/api/route.test.ts": "saveDraft({});\n", "src/api/notes.ts": "// about saveDraft\n",
                   "lib/far.ts": "let saveDraftAll;\nsaveDraft(1);\nsaveDraft(2);\n", "lib/names.ts": "export { saveDraft };\n",
                   "dist/bundle.js": "saveDraft(5);\n", ".env": "saveDraft=1\n",
                   "data/large.ts": "saveDraft(3);\n" + "// data\n" * (SEARCHED_FILE_BYTES // 8)})
        cls.base = cls.commit()
        cls.write({"src/draft.ts": RULE + "\n"})
        cls.head = cls.commit()
        cls.files = from_unified(snapshot(cls.root, cls.base, cls.head, False)[2])

    def review(self, verify_files="repository", verdict=None):
        def provider(model, system, data, timeout, **_):
            data = json.loads(data)
            if model.id == "main":
                return answer(findings=[NEVER])
            self.guide, self.sent = system, data
            return answer(confirmed=[], refuted=[{"id": data["candidates"][0]["id"], **verdict}] if verdict else [])
        cfg = config(verify_files=verify_files, exclude=["dist/**"])
        return run_review(cfg, self.files, provider=provider, repository=Repository(self.root, self.head, self.files, cfg))

    def test_calls_come_first_and_tests_last_with_one_line_of_each_file(self):
        self.review()
        self.assertEqual(self.sent["mentions"], {"saveDraft": [
            f"src/api/route.ts:3|{CALL}", "data/large.ts:1|saveDraft(3);", "lib/far.ts:2|saveDraft(1);"], "dropDraft": []})
        self.assertIn("other lines of the repository", self.guide)
        self.assertIn("An empty list means that no other line uses it", self.guide)
        with patch("codemurphy.review._USES_PER_NAME", 9):
            self.review()
        self.assertEqual([row.split(":")[0] for row in self.sent["mentions"]["saveDraft"][3:]],
                         ["src/api/notes.ts", "lib/names.ts", "src/api/route.test.ts"])

    def test_reading_only_the_files_of_the_findings_searches_nothing(self):
        with patch.object(Repository, "uses", side_effect=AssertionError("searched")):
            self.review(True)
        self.assertNotIn("mentions", self.sent)
        self.assertIn("other lines of the changed files", self.guide)

    def test_a_line_of_an_unchanged_file_can_disprove_the_finding(self):
        report = self.review(verdict={"reason": "The route calls it.", "evidence": {
            "path": "src/api/route.ts", "line": 3, "quote": CALL}})
        self.assertEqual(report["verification"]["refuted"][0]["evidence"]["path"], "src/api/route.ts")
        self.assertEqual((report["findings"], report["warnings"]), ([], []))

    def test_a_search_that_fails_is_told_and_the_check_goes_on(self):
        with patch.object(Repository, "grep", side_effect=GitError("timed out")):
            report = self.review()
        self.assertEqual((report["verification"]["failed_requests"], self.sent.get("mentions")), (0, None))
        self.assertIn("could not be searched", report["warnings"][0])

    def test_the_download_leaves_large_files_out_and_still_searches_the_others(self):
        with github_repository("acme/shop", self.head, self.files, load_config(), None, url=self.root.as_uri(),
                               to_search=True) as repository:
            self.assertEqual(repository.absent, {"data/large.ts"})
            self.assertEqual({path for path, _, _ in repository.uses(["saveDraft"])} & {"data/large.ts", "lib/far.ts"}, {"lib/far.ts"})
            self.assertIn("src/draft.ts:1", Session(repository).run("code_search", json.dumps({"search_text": "store("}))
                          .replace("File: ", "").replace("\n", ":"))
            with self.assertRaisesRegex(ToolError, "too large"):
                repository.lines("data/large.ts")

    def test_configuration(self):
        self.assertEqual(config(verify_files="repository").verify_files, "repository")
        for bad in ("all", 1, None):
            with self.assertRaisesRegex(ConfigError, 'true, false, or "repository"'):
                config(verify_files=bad)
        with self.assertRaisesRegex(ConfigError, "requires review.verify_with"):
            config(two=False, verify_files="repository")


class DownloadTests(TestCase):
    github = test_verify_files.CommandTests.github

    def test_the_repository_is_downloaded_once_and_only_for_a_finding(self):
        whole = SimpleNamespace(absent=(), unsearched=False, uses=lambda names: [("lib/far.py", 1, "raw size_of(x)")],
                                _blob=lambda path: b"checked = size_of(x)\n")
        found = finding("x.py", 2, "test = True", detail="Nobody calls `size_of`.")
        for findings, downloads in (([], 0), ([found], 1)):
            _, report = self.github(findings=findings, fetch=lambda *a, **k: nullcontext(whole), verify_files="repository")
            self.assertEqual((self.downloads, report["warnings"]), (downloads, []))
        self.assertEqual(self.sent[1][1]["mentions"], {"size_of": ["lib/far.py:1|checked = size_of(x)"]})
        self.assertEqual(self.fetched.kwargs, {"to_search": True})

    def test_without_the_download_the_verifier_reads_the_files_of_the_findings(self):
        reads, report = self.github(findings=[finding("x.py", 2, "test = True", detail="Nobody calls `size_of`.")],
                                    verify_files="repository")
        self.assertEqual((len(reads), self.downloads), (3, 1))
        self.assertIn("1|guard()", self.sent[1][1]["candidate_files"][0])
        self.assertIn("could not be searched", report["warnings"][0])

    def test_a_reviewer_that_explores_already_has_the_repository(self):
        _, report = self.github(findings=[finding("x.py", 2, "test = True", detail="Nobody calls `size_of`.")],
                                verify_files="repository", context={"explore": True})
        self.assertEqual(self.downloads, 1)
        self.assertIn("could not be fetched", report["warnings"][0])
