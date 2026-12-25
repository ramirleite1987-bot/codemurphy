"""review.verify_files: the verifier reads the files of the findings, and nobody else reads anything."""
import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from codemurphy.cli import main
from codemurphy.config import ConfigError, load_config
from codemurphy.diff import parse_patch
from codemurphy.explore import Repository, Session, ToolError
from codemurphy.github import PullFiles
from codemurphy.gitlocal import GitError
from codemurphy.providers import ModelError, Reply
from codemurphy.review import _candidate_files, _mentions, _Pack, _removed, run_review

from test_explore import Project
from test_github import HEAD, PREFIX, REPO, FakeGitHub, pull
from test_review_stages import added, answer, config, finding

LINE = "export const size = (c) => total(c.items);"


def git_objects(files, commit=HEAD):
    """The Git Data API of one commit holding `files` (path to text)."""
    responses, root = {}, {}
    for path, text in files.items():
        *folders, name = path.split("/")
        node = root
        for folder in folders:
            node = node.setdefault(folder, {})
        node[name] = text.encode()

    def store(node):
        sha = hashlib.sha1(repr(node).encode()).hexdigest()
        if isinstance(node, bytes):
            responses[f"/repos/{REPO}/git/blobs/{sha}"] = {
                "sha": sha, "size": len(node), "encoding": "base64", "content": base64.b64encode(node).decode()}
            return {"type": "blob", "mode": "100644", "sha": sha, "size": len(node)}
        entries = [{"path": name, **store(child)} for name, child in node.items()]
        responses[f"/repos/{REPO}/git/trees/{sha}"] = {"tree": entries}
        return {"type": "tree", "mode": "040000", "sha": sha}
    responses[f"/repos/{REPO}/git/commits/{commit}"] = {"sha": commit, "tree": {"sha": store(root)["sha"]}}
    return responses


def session(files, *patches, **options):
    """A session whose repository holds `files` (path to list of lines)."""
    repository = Repository(None, None, patches, load_config(options.pop("raw", None)))

    def lines(path):
        if path not in files:
            raise ToolError(f"{path} does not exist after the change.")
        return tuple(files[path])
    repository._lines = lines
    return Session(repository)


class VerifierTests(Project):
    def review(self, *, policy="refute", findings=None, verdict=None, **options):
        self.sent = []

        def provider(model, system, data, timeout, **extra):
            data = json.loads(data)
            self.sent.append((model.id, system, data, extra))
            if model.id == "main":
                return answer(findings=[finding("src/cart.ts", 2, LINE)] if findings is None else findings)
            [candidate] = data["candidates"]
            if policy == "confirm":
                return answer(confirmed=[] if verdict is None else [{"id": candidate["id"], "quote": LINE}])
            return answer(verdicts=[{"id": candidate["id"], "reason": "Guarded.", **verdict}])
        cfg = config(verify_policy=policy, exclude=["dist/**"], **{"verify_files": True, **options})
        return run_review(cfg, self.files, provider=provider, repository=Repository(self.root, self.head, self.files, cfg))

    def test_only_the_verifier_reads_and_in_its_single_request(self):
        report = self.review(verdict={"verdict": "refuted", "evidence": {
            "path": "src/total.ts", "line": 2, "quote": "if (!items) return 0;"}})
        self.assertEqual([x[0] for x in self.sent], ["main", "check"])
        self.assertTrue(all("tools" not in x[3] for x in self.sent))
        (_, reviewer, batch, _), (_, verifier, data, _) = self.sent
        self.assertNotIn("changed_files", batch)
        self.assertNotIn("candidate_files", reviewer)
        self.assertIn("candidate_files", verifier)
        self.assertEqual(data["input"], batch)
        [shown] = data["candidate_files"]
        self.assertIn(f"Lines: 1-2\n1|import {{ total }} from './total';\n2|{LINE}", shown)
        # The quoted line is in no batch: it was found in the repository.
        self.assertEqual((report["findings"], report["verification"]["refuted"][0]["evidence"]["path"]), ([], "src/total.ts"))
        self.assertEqual(report["context_trace"][0]["verifier"]["explored"],
                         [{"tool": "file_read", "target": "src/cart.ts", "start_line": 1, "end_line": 2}])
        self.assertEqual(report["verification"]["exploration"]["tool_calls"], {"file_read": 1})
        self.assertNotIn("exploration", report["models"]["main"])

    def test_the_confirm_policy_reads_too(self):
        for verdict, kept in ((None, 0), (True, 1)):
            report = self.review(policy="confirm", verdict=verdict)
            self.assertEqual(len(report["findings"]), kept)
            self.assertIn("reject a finding that this code contradicts", self.sent[1][1])
            self.assertEqual(len(self.sent[1][2]["candidate_files"]), 1)

    def test_a_file_that_is_too_much_for_the_verifier_is_left_out(self):
        for options, requests, failed in (({"split_batches": True}, [True, False], 0), ({}, [True], 1),
                                          ({"split_batches": True, "verify_files": False}, [False], 1)):
            seen = []

            def provider(model, system, data, timeout, **_):
                data = json.loads(data)
                if model.id == "main":
                    return answer(findings=[finding("src/cart.ts", 2, LINE)])
                seen.append("candidate_files" in data)
                self.assertEqual("candidate_files" in system, seen[-1])
                if seen[-1] or not options.get("verify_files", True):
                    raise ModelError("empty", too_much=True)
                return answer(confirmed=[{"id": data["candidates"][0]["id"], "quote": LINE}])
            cfg = config(**{"verify_files": True, **options})
            with self.subTest(options=options):
                report = run_review(cfg, self.files, provider=provider, repository=Repository(self.root, self.head, self.files, cfg))
                self.assertEqual((seen, report["verification"]["failed_requests"], len(report["findings"])),
                                 (requests, failed, 1 - failed))

    def test_off_sends_what_it_sent_before(self):
        report = self.review(verify_files=False, verdict={"verdict": "unproven", "evidence": {}})
        self.assertEqual(set(self.sent[1][2]), {"input", "candidates"})
        self.assertNotIn("mentions", self.sent[1][1])
        self.assertNotIn("exploration", report["verification"])

    def test_nothing_is_read_without_a_finding(self):
        with patch.object(Repository, "lines", side_effect=AssertionError("read")):
            report = self.review(findings=[])
        self.assertEqual((len(self.sent), report["verification"]["requests"]), (1, 0))

    def test_it_needs_a_verifier(self):
        with self.assertRaisesRegex(ConfigError, "verify_files requires review.verify_with"):
            config(two=False, verify_files=True)


class ExcerptTests(TestCase):
    def read(self, files, issues, *patches):
        return _candidate_files(session(files, *patches), issues)

    def test_a_removed_line_is_shown_where_it_used_to_be(self):
        # 400 lines arrive at the top, so old line 11 of a file of 700 lines now sits near line 411.
        body = [f"line {n}" for n in range(1, 701)]
        patch_text = ("@@ -1,1 +1,401 @@\n" + "+new\n" * 400 + " line 1\n@@ -9,4 +409,2 @@\n line 9\n-line 10\n-gone\n line 12")
        after = ["new"] * 400 + body[:9] + body[11:]
        issue = finding("a.ts", 11, "gone", side="LEFT")
        shown, head = self.read({"a.ts": after}, [issue], parse_patch("a.ts", patch_text))
        self.assertIn("Lines: 290-530", shown)
        self.assertIn("Lines: 1-60", head)

    def test_a_large_file_shows_its_top_and_the_code_around_each_finding(self):
        body = [f"line {n}" for n in range(1, 3001)]
        shown = self.read({"a.ts": body}, [finding("a.ts", n) for n in (2000, 2100, 90)])
        self.assertEqual([x.split("\n")[2] for x in shown], ["Lines: 1-210", "Lines: 1880-2220"])
        # Long lines leave less room: fewer around the finding, which is always there.
        for width, window in ((190, "Lines: 1940-2060"), (240, "Lines: 1970-2030"), (390, "Lines: 1990-2010")):
            [shown, _] = self.read({"a.ts": ["x" * width] * 3000}, [finding("a.ts", 2000)])
            self.assertEqual(shown.split("\n")[2], window)

    def test_the_total_is_bounded_and_serious_findings_come_first(self):
        files = {f"f{n}.ts": ["y" * 90] * 900 for n in range(12)}
        shown = self.read(files, [finding(f"f{n}.ts", 450) for n in range(11, -1, -1)])
        self.assertIn("File: f11.ts", shown[0])
        self.assertLess(sum(map(len, shown)), 70_000)
        self.assertEqual({x.split()[1] for x in shown}, set(files))

    def test_a_deleted_file_is_said_to_be_gone(self):
        [shown] = self.read({}, [finding("a.ts", 1, side="LEFT")])
        self.assertEqual(shown, "Error: a.ts does not exist after the change.")


class MentionTests(TestCase):
    def mentions(self, files, issue, *patches, batch=()):
        return _mentions(session(files, *patches), _Pack(tuple(batch), "", "", {}, {}, {}), [issue])

    def test_uses_in_other_changed_files_are_listed(self):
        rule = added("rule.ts", "export const ceilingReached = (used, limit) => used >= limit;")
        watch = added("watch.ts", "if (ceilingReached(lead.used, limit)) skip();", "const ceilingReachedAt = 1;")
        issue = finding("rule.ts", 1, title="ceilingReached is never called", detail="No line calls it, so `limit` is ignored.")
        found = self.mentions({"rule.ts": [rule.lines[0].text]}, issue, rule, watch, batch=rule.lines)
        self.assertEqual(found["ceilingReached"], ["watch.ts:1|if (ceilingReached(lead.used, limit)) skip();"])

    def test_prose_is_not_a_name_and_each_name_has_a_cap(self):
        lines = [f"const {name} = useThing();" for name in ("alpha", "breaks") for _ in range(9)]
        found = self.mentions({"a.ts": lines}, finding("a.ts", 1, title="It breaks", detail="The hook useThing breaks alpha."))
        self.assertEqual({name: len(rows) for name, rows in found.items()}, {"useThing": 5})


class RemovedTests(TestCase):
    """What the rest of the change removes, which the files after it can only show by its absence."""
    deploy = parse_patch("deploy.yml", "@@ -1,6 +1,3 @@\n name: deploy\n-strategy:\n-  matrix: [web, api]\n-}\n-timeout: 5\n env: prod\n"
                         "+    timeout: 5\n@@ -90,2 +87,2 @@\n steps:\n-- run: deploy.sh\n+- run: deploy-all.sh")

    def removed(self, issue, *patches, batch=()):
        return _removed(session({}, *patches), _Pack(tuple(batch), "", "", {}, {}, {}), [issue])

    def test_the_rest_of_the_file_is_listed_without_what_the_batch_shows_or_only_moves(self):
        issue = finding("deploy.yml", 88, "- run: deploy-all.sh", title="The job still runs once per service")
        batch = [line for line in self.deploy.lines if line.number > 80]
        self.assertEqual(self.removed(issue, self.deploy, batch=batch), {"deploy.yml": ["2|strategy:", "3|  matrix: [web, api]"]})
        self.assertEqual(self.removed(issue, self.deploy, batch=self.deploy.lines), {})

    def test_other_files_only_count_where_they_used_a_name_of_the_finding(self):
        caller = parse_patch("caller.ts", "@@ -1,3 +1,1 @@\n-import { saveDraft } from './draft';\n-const other = 1;\n run();")
        issue = finding("draft.ts", 1, title="A caller still needs saveDraft", detail="caller.ts imports it.")
        self.assertEqual(self.removed(issue, caller, self.deploy), {"caller.ts": ["1|import { saveDraft } from './draft';"]})

    def test_lines_that_share_a_word_with_the_finding_come_first_and_the_order_is_that_of_the_file(self):
        old = parse_patch("a.ts", "@@ -1,90 +0,0 @@\n" + "\n".join(
            f"-const {'retries' if n in (70, 80) else 'value'}{n} = {'x' * 180};" for n in range(1, 91)))
        [rows] = self.removed(finding("b.ts", 1, title="`retries70` and `retries80` are read"), old).values()
        self.assertEqual([row.split("|")[0] for row in rows], ["70", "80"])
        [rows] = self.removed(finding("a.ts", 95, title="`retries70` and `retries80` are read"), old).values()
        self.assertEqual([int(row.split("|")[0]) for row in rows], [*range(1, len(rows) - 1), 70, 80])
        self.assertLess(sum(map(len, rows)), 6_200)

    def test_a_removed_line_settles_that_the_old_code_is_still_there(self):
        sent = []

        def provider(model, system, data, timeout, **_):
            data = json.loads(data)
            if model.id == "main":
                last = any("deploy-all" in row[-1] for row in data["diff"])
                return answer(findings=[finding("deploy.yml", 88, "- run: deploy-all.sh")] if last else [])
            sent.append((system, data))
            return answer(confirmed=[], refuted=[{"id": data["candidates"][0]["id"], "reason": "The matrix is gone.", "evidence": {
                "path": "deploy.yml", "side": "LEFT", "line": 3, "quote": "matrix: [web, api]"}}])
        after = ["name: deploy", "env: prod", "    timeout: 5", *[""] * 83, "steps:", "- run: deploy-all.sh"]
        cfg = config(verify_files=True, chunk_chars=256)
        report = run_review(cfg, [self.deploy], provider=provider, formal=True,
                            repository=session({"deploy.yml": after}, self.deploy).repository)
        [(system, data)] = sent
        self.assertNotIn("matrix", json.dumps(data["input"]))
        self.assertIn("3|  matrix: [web, api]", data["removed"]["deploy.yml"])
        self.assertIn("removed, when present, lists lines that the rest of this change removes", system)
        self.assertEqual((report["verification"]["refuted"][0]["evidence"]["side"], report["verification"]["unresolved_ids"]),
                         ("LEFT", []))


class PullFilesTests(TestCase):
    files = {"src/a.ts": "one\ntwo\n", "dist/x.js": "x", ".env": "A=1"}

    def reader(self, **changes):
        api = FakeGitHub({**git_objects(self.files), **changes})
        target = SimpleNamespace(repo=REPO, head=HEAD, files=())
        return api, PullFiles(api, target, load_config({"review": {"exclude": ["dist/**"]}}))

    def test_a_file_is_read_once_through_the_api(self):
        api, files = self.reader()
        self.assertEqual((files.lines("src/a.ts"), files.lines("src/a.ts")), (("one", "two"), ("one", "two")))
        self.assertEqual(len(api.calls), 4)  # commit, two trees, blob
        for hidden in ("dist/x.js", ".env"):
            with self.assertRaisesRegex(ToolError, "excluded"):
                files.lines(hidden)
        self.assertEqual(len(api.calls), 4)

    def test_a_missing_file_is_not_a_problem_but_a_refused_read_is(self):
        _, files = self.reader()
        with self.assertRaisesRegex(ToolError, "does not exist after the change"):
            files.lines("src/gone.ts")
        self.assertEqual(files.problems(), [])
        api, files = self.reader(**{f"/repos/{REPO}/git/commits/{HEAD}": {}})
        for _ in range(2):
            with self.assertRaisesRegex(ToolError, "could not be read"):
                files.lines("src/a.ts")
        self.assertEqual((len(api.calls), files.problems()), (1, ["Invalid GitHub object response"]))


class CommandTests(TestCase):
    def github(self, *, findings, context=None, objects=True, fetch=GitError("offline"), verify_files=True):
        entry = {"filename": "x.py", "additions": 1, "deletions": 0, "patch": "@@ -1 +1,2 @@\n guard()\n+test = True"}
        head = git_objects({"x.py": "guard()\ntest = True\n"}) if objects else {f"/repos/{REPO}/git/commits/{HEAD}": {}}
        api = FakeGitHub({PREFIX: pull(), PREFIX + "/files?per_page=100&page=1": [entry], **head})
        self.sent = []

        def provider(model, system, data, timeout, **extra):
            self.sent.append((model.id, json.loads(data) if isinstance(data, str) else data, extra))
            return answer(findings=findings) if model.id == "main" else answer(confirmed=[])
        raw = {"models": [{"id": "main", "model": "a", "api_key_env": None}, {"id": "check", "model": "b", "api_key_env": None}],
               "review": {"verify_with": "check", "verify_files": verify_files}, "context": context or {}}
        with TemporaryDirectory() as folder, patch("codemurphy.cli.GitHub", return_value=api), \
                patch("codemurphy.cli.github_repository", side_effect=fetch) as download, \
                patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(*a, provider=provider, **k)):
            path, output = Path(folder) / "config.json", Path(folder) / "report.json"
            path.write_text(json.dumps(raw))
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                main(["github", "--repo", REPO, "--pr", "5", "--config", str(path), "--format", "json", "--output", str(output)])
            self.downloads, self.fetched = download.call_count, download.call_args
            return [path for path, _ in api.calls if "/git/" in path], json.loads(output.read_text())

    def test_the_api_gives_the_file_of_a_finding_and_nothing_else(self):
        reads, report = self.github(findings=[finding("x.py", 2, "test = True")])
        self.assertEqual((len(reads), self.downloads), (3, 0))
        self.assertIn("1|guard()\n2|test = True", self.sent[1][1]["candidate_files"][0])
        self.assertEqual(report["warnings"], [])
        reads, _ = self.github(findings=[])
        self.assertEqual((reads, len(self.sent)), ([], 1))

    def test_an_unreadable_file_leaves_a_warning_and_the_check_from_the_diff(self):
        _, report = self.github(findings=[finding("x.py", 2, "test = True")], objects=False)
        self.assertEqual(report["verification"]["failed_requests"], 0)
        self.assertIn("could not read every file with a finding", report["warnings"][0])

    def test_a_failed_download_for_the_reviewer_still_lets_the_verifier_read(self):
        reads, report = self.github(findings=[finding("x.py", 2, "test = True")], context={"explore": True})
        self.assertEqual((len(reads), self.downloads), (3, 1))
        self.assertTrue(all("tools" not in extra for _, _, extra in self.sent))
        self.assertIn("could not be fetched", report["warnings"][0])
