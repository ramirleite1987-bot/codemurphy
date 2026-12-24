"""The reviewer can look around the repository: tools, conversation, citations, budgets and fallbacks."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from codemurphy import explore
from codemurphy.benchmark import evaluate, load_suite
from codemurphy.cli import main
from codemurphy.config import ConfigError, Explore, load_config
from codemurphy.context import Reference
from codemurphy.diff import from_unified
from codemurphy.explore import CHECKPOINT, FINAL, NUDGE, SUBMIT, Repository, Session, converse, github_repository
from codemurphy.gitlocal import GitError, snapshot
from codemurphy.http import RequestError
from codemurphy.providers import ModelError, Reply, ToolCall, call
from codemurphy.review import DEADLINE_ERROR, config_fingerprint, run_review

from test_github import HEAD, PREFIX, REPO, FakeGitHub, changed, pull

GUARD = "export function total(items) {\n  if (!items) return 0;\n  return items.length;\n}\n"
PEM = "-----BEGIN PRIVATE KEY-----\nMIIsecretbody\n-----END PRIVATE KEY-----\n"


def run_git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Project(TestCase):
    """A small TypeScript repository with a base commit and a change."""

    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        run_git(cls.root, "init", "-q")
        cls.write({"src/total.ts": GUARD, "src/cart.ts": "import { total } from './total';\n",
                   "src/old.ts": "export const old = 1;\n", ".env": "TOKEN=total\n",
                   "dist/bundle.ts": "total total\n", "keys.txt": "total\n" + PEM, "logo.bin": "total\0"})
        cls.base = cls.commit()
        cls.write({"src/cart.ts": "import { total } from './total';\nexport const size = (c) => total(c.items);\n",
                   "src/new.ts": "export const fresh = 1;\n"})
        cls.head = cls.commit()
        cls.files = from_unified(snapshot(cls.root, cls.base, cls.head, False)[2])

    @classmethod
    def write(cls, files):
        for name, text in files.items():
            path = cls.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    @classmethod
    def commit(cls):
        run_git(cls.root, "add", "-Af")
        run_git(cls.root, "commit", "-qm", "x")
        return run_git(cls.root, "rev-parse", "HEAD")

    def config(self, *, models=None, review=None, on=True):
        return load_config({"models": models or [{"id": "m", "model": "fixture", "api_key_env": None}],
                            "review": {"exclude": ["dist/**"], **(review or {})}, "context": {"explore": on}})

    def repository(self, **options):
        return Repository(self.root, options.pop("commit", self.head), self.files, self.config(**options))

    def tool(self, name, _session=None, **args):
        return (_session or Session(self.repository())).run(name, json.dumps(args))


class ToolTests(Project):
    def test_file_read_numbers_lines_and_registers_a_citation(self):
        session = Session(self.repository())
        text = self.tool("file_read", session, file_path="./src/total.ts", start_line="2", end_line=3)
        self.assertEqual(text, "File: src/total.ts (4 lines)\nCitation id: repo:1\nLines: 2-3\n"
                               "2|  if (!items) return 0;\n3|  return items.length;")
        ref = session.refs["repo:1"]
        self.assertEqual((ref.path, ref.start_line, ref.commit), ("src/total.ts", 2, self.head))
        self.assertEqual(session.log, [{"tool": "file_read", "target": "src/total.ts", "start_line": 2, "end_line": 3}])

    def test_file_read_is_bounded(self):
        repository = self.repository()
        repository._lines = lambda path: tuple(f"line {n}" for n in range(1, 701))
        session = Session(repository)
        text = self.tool("file_read", session, file_path="src/total.ts")
        self.assertIn("Lines: 1-500\nTruncated: ask for start_line 501", text)
        repository._lines = lambda path: ("x" * 900,) * 100
        text = self.tool("file_read", session, file_path="src/total.ts")
        self.assertLess(len(text), explore.MAX_RESULT_CHARS + 500)
        # Only the lines the model saw can be cited.
        self.assertIn(f"Lines: 1-{len(session.refs['repo:2'].text.splitlines())}\n", text)

    def test_reads_refuse_everything_outside_the_review(self):
        for path in (".env", "dist/bundle.ts", "../outside", "/etc/passwd", "src", "src/missing.ts", "logo.bin"):
            with self.subTest(path=path):
                session = Session(self.repository())
                self.assertTrue(self.tool("file_read", session, file_path=path).startswith("Error: "))
                self.assertEqual(session.refs, {})

    def test_include_limits_the_review_but_not_the_context(self):
        repository = self.repository(review={"include": ["src/cart.ts"], "exclude": []})
        self.assertIn("return items.length", self.tool("file_read", Session(repository), file_path="src/total.ts"))

    def test_search_filters_and_redacts(self):
        text = self.tool("code_search", search_text="TOTAL")
        self.assertIn("File: src/cart.ts\n1|import { total } from './total';\n2|export const size", text)
        self.assertIn("File: src/total.ts\n1|export function total(items) {", text)
        for hidden in (".env", "dist/", "logo.bin"):
            self.assertNotIn(hidden, text)
        # The middle line of a key does not look like one by itself.
        text = self.tool("code_search", search_text="MIIsecret")
        self.assertIn("keys.txt", text)
        self.assertNotIn("secretbody", text)

    def test_search_options(self):
        self.assertIn("No matches", self.tool("code_search", search_text="TOTAL", case_sensitive=True))
        self.assertIn("No matches", self.tool("code_search", search_text="total.*items"))
        text = self.tool("code_search", search_text=r"total\(.*items", use_perl_regexp=True, file_patterns=["src/"])
        self.assertIn("src/cart.ts", text)
        text = self.tool("code_search", search_text="total", file_patterns=["src/", ":(exclude)src/cart.ts"])
        self.assertNotIn("src/cart.ts", text)
        self.assertTrue(self.tool("code_search", search_text="(", use_perl_regexp=True).startswith("Error: "))
        self.assertTrue(self.tool("code_search", search_text="x", file_patterns=["../x"]).startswith("Error: "))
        for bad in (":(icase)../x", ":!../x", ":^../x"):
            self.assertTrue(self.tool("code_search", search_text="x", file_patterns=[bad]).startswith("Error: "))
        # Text that looks like an option is still text.
        self.assertIn("No matches", self.tool("code_search", search_text="--open-files-in-pager=touch x"))

    def test_search_says_when_matches_are_left_out(self):
        with patch.object(explore, "MAX_MATCHES", 1):
            text = self.tool("code_search", search_text="total", file_patterns=["src/"])
        self.assertIn("not every match is shown", text)
        self.assertEqual(text.count("|"), 1)

    def test_find_and_diff(self):
        self.assertEqual(self.tool("file_find", query_name="TOTAL"), "src/total.ts")
        self.assertEqual(self.tool("file_find", query_name="src/"),
                         "src/cart.ts\nsrc/new.ts\nsrc/old.ts\nsrc/total.ts")
        self.assertEqual(self.tool("file_find", query_name=".env"), "No matching files.")
        text = self.tool("file_read_diff", path_array=["./src/cart.ts", "src/total.ts"])
        self.assertIn("==== src/cart.ts ====\n 1|import { total } from './total';\n+2|export const size", text)
        self.assertIn("==== src/total.ts ====\nNot part of this change.", text)

    def test_bad_calls_are_answered_not_raised(self):
        session = Session(self.repository())
        for name, arguments in (("rm", "{}"), ("file_read", "["), ("file_read", "[]"), ("file_read", "{}"),
                                ("file_read", '{"file_path": "a\\u0000b"}'), ("file_read", '{"file_path": "\\ud800"}'),
                                ("file_read", '{"file_path": "src/total.ts", "start_line": 90}'),
                                ("file_read", '{"file_path": "src/total.ts", "start_line": 1.5}'),
                                ("code_search", '{"search_text": "x", "file_patterns": [1]}'),
                                ("file_read_diff", '{"path_array": []}')):
            with self.subTest(name=name, arguments=arguments):
                self.assertTrue(session.run(name, arguments).startswith("Error: "))

    def test_the_index_can_be_explored(self):
        repository = self.repository(commit=None)
        self.assertIn("total(c.items)", self.tool("file_read", Session(repository), file_path="src/cart.ts"))
        self.assertIn("src/cart.ts", self.tool("code_search", Session(repository), search_text="c.items"))
        self.assertIn("src/new.ts", self.tool("file_find", Session(repository), query_name="new"))
        # Index stage notation (":0:.env") must never bypass sensitive or excluded path checks.
        for bypass in ("0:.env", "0:dist/bundle.ts", "1:.env", "2:.env", "3:.env"):
            with self.subTest(bypass=bypass):
                session = Session(repository)
                self.assertTrue(self.tool("file_read", session, file_path=bypass).startswith("Error: "))
                self.assertEqual(session.refs, {})

    def test_changed_files_listing_is_bounded(self):
        repository = self.repository()
        with patch.object(explore, "MAX_CHANGED_FILES", 1):
            self.assertEqual(len(repository.changed_files(())), 1)

    def test_fetches_one_commit_without_a_checkout(self):
        config = self.config()
        with github_repository("acme/shop", self.head, self.files, config, "synthetic", url=str(self.root)) as repository:
            root = repository.root
            session = Session(repository)
            self.assertIn("return items.length", self.tool("file_read", session, file_path="src/total.ts"))
            self.assertEqual(session.refs["repo:1"].repo, "acme/shop")
            self.assertFalse(list(root.rglob("*.ts")))
            self.assertNotIn("synthetic", (root / "config").read_text())
        self.assertFalse(root.exists())
        with self.assertRaises(GitError), github_repository("acme/shop", "f" * 40, (), config, None, url=str(self.root)):
            pass

    def test_the_token_only_travels_in_the_environment(self):
        with patch.dict("os.environ", {"GIT_CONFIG_COUNT": "2"}):
            env = explore._fetch_env("synthetic")
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_3"]),
                         ("4", "http.https://github.com/.extraheader"))
        self.assertNotIn("GIT_CONFIG_KEY_0", env)
        self.assertEqual(explore._fetch_env(None)["GIT_CONFIG_COUNT"].isdecimal(), True)


def use(name, _id="c1", **args):
    return Reply("", 10, 5, tool_calls=(ToolCall(_id, name, json.dumps(args)),),
                 message={"content": "", "tool_calls": [{"id": _id}]})


class ConversationTests(Project):
    def talk(self, replies, limits=Explore(), **options):
        """Play scripted replies; return the submitted text and each request's messages and tool names."""
        seen, replies = [], iter(replies)

        def ask(messages, tools):
            seen.append((list(messages), [t["name"] for t in tools]))
            return next(replies)
        session = Session(self.repository())
        return converse(ask, "diff", {"name": SUBMIT}, session, limits, **options), seen

    def test_results_go_back_to_the_model(self):
        answer, seen = self.talk([use("file_read", file_path="src/total.ts"), use(SUBMIT, findings=[])])
        self.assertEqual(json.loads(answer), {"findings": []})
        self.assertEqual([m["role"] for m in seen[1][0]], ["user", "assistant", "tool"])
        self.assertIn("if (!items) return 0;", seen[1][0][2]["content"])
        self.assertEqual(seen[0][1], ["code_search", "file_read", "file_read_diff", "file_find", SUBMIT])

    def test_the_last_round_can_only_submit(self):
        reads = [use("file_find", query_name="x")] * 2
        _, seen = self.talk([*reads, use(SUBMIT, findings=[])], Explore(rounds=2))
        self.assertEqual((seen[2][1], seen[2][0][-1]["content"]), ([SUBMIT], FINAL))
        with self.assertRaisesRegex(ModelError, "without submitting"):
            self.talk([*reads, use("file_find", query_name="x")], Explore(rounds=2))

    def test_text_and_time_budgets_end_the_exploration(self):
        read = use("file_read", file_path="src/total.ts")
        _, seen = self.talk([read, use(SUBMIT)], Explore(max_chars=20))
        self.assertEqual(seen[1][1], [SUBMIT])
        _, seen = self.talk([use(SUBMIT)], stop_at=0)
        self.assertEqual(seen[0][1], [SUBMIT])
        many = Reply("", 1, 1, tool_calls=read.tool_calls * 3, message={})
        _, seen = self.talk([many, use(SUBMIT)], Explore(max_chars=20))
        self.assertEqual([m["content"].startswith("Error: over") for m in seen[1][0] if m["role"] == "tool"],
                         [False, True, True])

    def test_nudges_and_checkpoint(self):
        _, seen = self.talk([Reply("Let me think", 1, 1, message={"content": "Let me think"}), use(SUBMIT)])
        self.assertEqual(seen[1][0][-1]["content"], NUDGE)
        _, seen = self.talk([use("code_search", search_text="total")] * 3 + [use(SUBMIT)])
        self.assertEqual([m["content"] for m in seen[3][0] if m["role"] == "user"], ["diff", CHECKPOINT])
        # When the budget runs out right after idle turns or the third search, only FINAL is appended.
        idle_reply = Reply("Thinking", 1, 1, message={"content": "Thinking"})
        _, seen = self.talk([idle_reply] * 3 + [use(SUBMIT)])
        self.assertEqual((seen[3][0][-2]["role"], seen[3][0][-1]["content"]), ("assistant", FINAL))
        _, seen = self.talk([use("code_search", search_text="total")] * 3 + [use(SUBMIT)], Explore(rounds=3))
        self.assertEqual([m["content"] for m in seen[3][0] if m["role"] == "user"], ["diff", FINAL])

    def test_an_answer_written_as_text_counts(self):
        self.assertEqual(self.talk([Reply('{"findings": []}', 1, 1)])[0], '{"findings": []}')


FINDING = {"path": "src/cart.ts", "side": "RIGHT", "line": 2, "quote": "export const size = (c) => total(c.items);",
           "category": "correctness", "severity": "high", "confidence": .9, "title": "Crash on an empty cart",
           "trigger": "A cart without items.", "impact": "The page fails.", "suggestion": "Guard it.",
           "verification": "Render an empty cart."}


class ReviewTests(Project):
    def review(self, provider, files=None, **options):
        config = self.config(**options)
        return run_review(config, files or self.files, provider=provider,
                          repository=Repository(self.root, self.head, self.files, config, "shop"))

    def scripted(self, *replies):
        replies, self.seen = iter(replies), []

        def provider(model, system, data, timeout, **options):
            self.seen.append((system, data, options))
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return provider

    def test_a_finding_can_cite_a_file_the_model_read(self):
        cited = {**FINDING, "citations": [{"id": "repo:1", "line": 3, "quote": "return items.length;"}]}
        report = self.review(self.scripted(use("file_read", file_path="src/total.ts"), use(SUBMIT, findings=[cited])))
        [finding] = report["findings"]
        self.assertEqual(finding["citations"], [{"id": "repo:1", "repo": "shop", "commit": self.head,
                                                 "path": "src/total.ts", "line": 3}])
        stats = report["models"]["m"]
        self.assertEqual((stats["requests"], stats["input_tokens"], stats["output_tokens"]), (1, 20, 10))
        self.assertEqual(stats["exploration"], {"turns": 2, "tool_calls": {"file_read": 1}, "fallbacks": 0,
                                                "fallback_reasons": []})
        self.assertEqual(report["context_trace"][0]["explored"]["m"][0]["target"], "src/total.ts")

    def test_lines_the_model_did_not_read_cannot_be_cited(self):
        cited = {**FINDING, "citations": [{"id": "repo:1", "line": 3, "quote": "return items.length;"}]}
        report = self.review(self.scripted(use("file_read", file_path="src/total.ts", end_line=2),
                                           use(SUBMIT, findings=[cited])))
        self.assertEqual(report["models"]["m"]["rejected_reasons"], {"unknown_context_line": 1})

    def test_the_prompt_lists_the_rest_of_the_change(self):
        cart = [f for f in self.files if f.path == "src/cart.ts"]
        self.review(self.scripted(use(SUBMIT, findings=[])), files=cart)
        system, messages, _ = self.seen[0]
        self.assertIn("Repository tools:", system)
        self.assertEqual(json.loads(messages[0]["content"])["changed_files"],
                         [{"path": "src/new.ts", "added": 1, "removed": 0}])

    def test_the_verifier_explores_too(self):
        models = [{"id": "m", "model": "a", "api_key_env": None}, {"id": "v", "model": "b", "api_key_env": None}]

        def provider(model, system, data, timeout, tools):
            if len(data) == 1:
                return use("file_read", file_path="src/total.ts")
            if model.id == "m":
                return use(SUBMIT, findings=[FINDING])
            self.assertIn("if (!items) return 0;", data[-1]["content"])
            return use(SUBMIT, confirmed=[])
        report = self.review(provider, models=models, review={"verify_with": "v"})
        self.assertEqual((report["verification"]["checked"], report["findings"]), (1, []))
        self.assertEqual(report["context_trace"][0]["verifier"]["explored"][0]["tool"], "file_read")

    def test_without_tool_support_the_diff_is_still_reviewed(self):
        report = self.review(self.scripted(ModelError("HTTP 400", status=400),
                                           Reply(json.dumps({"findings": [FINDING]}), 7, 3)))
        self.assertEqual(len(report["findings"]), 1)
        self.assertNotIn("Repository tools:", self.seen[1][0])
        self.assertNotIn("tools", self.seen[1][2])
        self.assertIn("1 of 1 batches were reviewed without looking around the repository (HTTP 400)",
                      report["warnings"][0])

    def test_a_bad_submission_falls_back_and_an_outage_does_not(self):
        bad = Reply("", 1, 1, tool_calls=(ToolCall("c", SUBMIT, "{"),), message={})
        report = self.review(self.scripted(bad, Reply('{"findings": []}', 2, 2)))
        self.assertEqual((report["models"]["m"]["failed_requests"], report["models"]["m"]["input_tokens"]), (0, 3))
        report = self.review(self.scripted(ModelError("HTTP 401", status=401)))
        self.assertEqual(report["models"]["m"]["errors"], ["HTTP 401"])
        self.assertEqual(len(self.seen), 1)

    def test_failed_fallback_and_deadline_do_not_report_a_completed_fallback(self):
        report = self.review(self.scripted(ModelError("HTTP 400", status=400), ModelError("HTTP 400", status=400)))
        self.assertEqual(report["models"]["m"]["failed_requests"], 1)
        self.assertEqual(report["models"]["m"]["exploration"]["fallbacks"], 0)
        self.assertEqual(report["warnings"], [])
        report = self.review(self.scripted(use("file_read", file_path="src/total.ts"), ModelError(DEADLINE_ERROR)))
        self.assertEqual(report["models"]["m"]["failed_requests"], 1)
        self.assertEqual(report["models"]["m"]["exploration"]["fallbacks"], 0)
        self.assertEqual(len(self.seen), 2)

    def test_deadline_caps_exploration_so_a_late_conversation_still_submits(self):
        times = iter((0.0, 90.0))
        # deadline = 100s, batch starts at 90s (10s left) -> stop_at is capped at 95s, leaving room to submit.
        with patch("time.perf_counter", side_effect=lambda: next(times, 95.0)):
            report = self.review(self.scripted(use(SUBMIT, findings=[])), review={"deadline": 100})
        self.assertEqual(report["models"]["m"]["failed_requests"], 0)
        self.assertEqual([t["name"] for t in self.seen[0][2]["tools"]], [SUBMIT])

    def test_linked_repo_id_named_repo_does_not_collide_with_explored_citations(self):
        linked = Reference("repo:1", "repo", self.base, "contract.md", "rule line")
        cited = {**FINDING, "citations": [{"id": "repo:1", "line": 1, "quote": "rule line"},
                                          {"id": "explored:1", "line": 1, "quote": "export function total(items) {"}]}
        config = self.config()
        report = run_review(config, self.files, refs=(linked,),
                            provider=self.scripted(use("file_read", file_path="src/total.ts"),
                                                   use(SUBMIT, findings=[cited])),
                            repository=Repository(self.root, self.head, self.files, config, "shop"))
        [finding] = report["findings"]
        self.assertEqual([c["id"] for c in finding["citations"]], ["repo:1", "explored:1"])
        self.assertEqual([c["path"] for c in finding["citations"]], ["contract.md", "src/total.ts"])

    def test_off_by_default(self):
        self.assertIsNone(load_config({}).explore)
        config = self.config(on=False)
        report = run_review(config, self.files, repository=self.repository(),
                            provider=self.scripted(Reply('{"findings": []}', 1, 1)))
        self.assertIsInstance(self.seen[0][1], str)
        self.assertNotIn("changed_files", self.seen[0][1])
        self.assertNotIn("exploration", report["models"]["m"])
        self.assertNotEqual(config_fingerprint(config), config_fingerprint(self.config()))

    def test_configuration(self):
        def read(value):
            return load_config({"context": {"explore": value}}).explore
        self.assertEqual((read(True), read(False), read({"rounds": 3})), (Explore(), None, Explore(rounds=3)))
        for value in ("yes", 1, {"rounds": 0}, {"rounds": 51}, {"max_chars": 1}, {"other": 1}):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                read(value)


class BenchmarkTests(Project):
    def suite(self, **case):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "suite.json"
        path.write_text(json.dumps({"id": "real", "cases": [{"id": "pr-1", "expected": [
            {"id": "crash", "path": "src/cart.ts", "side": "RIGHT", "start": 2, "category": "correctness"}], **case}]}))
        return path

    def test_a_case_can_name_commits_and_be_explored(self):
        suite = load_suite(self.suite(base=self.base, head=self.head), self.root)
        [case] = suite.cases
        self.assertEqual((case.commit, [f.path for f in case.files]), (self.head, ["src/cart.ts", "src/new.ts"]))
        replies = iter([use("file_read", file_path="src/total.ts"), use(SUBMIT, findings=[FINDING])])
        result = evaluate(suite, self.config(), provider=lambda *_, **__: next(replies), repository=self.root)
        self.assertEqual(result["candidates"]["m"]["own"]["tp"], 1)
        self.assertIs(result["inputs"]["pr-1"]["explored"], True)
        self.assertNotIn("explored", evaluate(suite, self.config(on=False), static_only=True)["inputs"]["pr-1"])

    def test_commits_need_a_clone_and_exclude_a_diff_file(self):
        for case, words in (({"base": self.base, "head": self.head}, "--repository"),
                            ({"base": "main", "head": self.head}, "commit SHAs"),
                            ({"diff": "x.diff", "base": self.base}, "either diff or base and head"),
                            ({"base": self.base}, "case head")):
            with self.subTest(words), self.assertRaisesRegex(ValueError, words):
                load_suite(self.suite(**case))

    def test_from_the_command_line(self):
        path = self.suite(base=self.base, head=self.head)
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["benchmark", str(path), "--repository", str(self.root), "--static-only"]), 0)
        self.assertIn("Common completed cases: 1/1", output.getvalue())


class ProtocolTests(TestCase):
    TOOL = {"name": "file_find", "description": "d", "parameters": {"type": "object"}}

    def send(self, provider, answer, data, **model):
        model = load_config({"models": [{"id": "m", "provider": provider, "model": "x", **model}]}).models[0]
        with patch("codemurphy.providers.json_request", return_value=answer) as request:
            reply = call(model, "system", data, 5, key="synthetic", tools=(self.TOOL,))
        return reply, request.call_args.kwargs["body"]

    def test_openai_conversation(self):
        calls = [{"id": "c1", "type": "function", "function": {"name": "file_find", "arguments": '{"query_name":"x"}'}}]
        answer = {"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": calls, "reasoning_content": "why", "refusal": None}}]}
        first = [{"role": "user", "content": "diff"}]
        reply, body = self.send("openai-compatible", answer, first, json_mode=True)
        self.assertEqual(body["tools"], [{"type": "function", "function": self.TOOL}])
        self.assertNotIn("response_format", body)
        self.assertEqual(reply.tool_calls, (ToolCall("c1", "file_find", '{"query_name":"x"}'),))
        _, body = self.send("openai-compatible", answer, first + [
            {"role": "assistant", "message": reply.message}, {"role": "tool", "id": "c1", "content": "found"}])
        self.assertEqual(body["messages"][2:], [
            {"role": "assistant", "content": "", "tool_calls": calls, "reasoning_content": "why"},
            {"role": "tool", "tool_call_id": "c1", "content": "found"}])

    def test_openrouter_returns_the_reasoning_only_to_a_conversation(self):
        answer = {"choices": [{"message": {"content": "{}"}}]}
        _, body = self.send("openrouter", answer, [{"role": "user", "content": "d"}], reasoning_effort="low")
        self.assertEqual(body["reasoning"], {"effort": "low", "exclude": False})

    def test_anthropic_conversation(self):
        content = [{"type": "thinking", "thinking": "why", "signature": "s"},
                   {"type": "tool_use", "id": "a", "name": "file_find", "input": {"query_name": "x"}},
                   {"type": "tool_use", "id": "b", "name": "file_find", "input": {}}]
        first = [{"role": "user", "content": "diff"}]
        reply, body = self.send("anthropic", {"content": content, "stop_reason": "tool_use"}, first)
        self.assertEqual(body["tools"], [{"name": "file_find", "description": "d", "input_schema": {"type": "object"}}])
        self.assertEqual([json.loads(x.arguments) for x in reply.tool_calls], [{"query_name": "x"}, {}])
        _, body = self.send("anthropic", {"content": []}, first + [
            {"role": "assistant", "message": reply.message}, {"role": "tool", "id": "a", "content": "1"},
            {"role": "tool", "id": "b", "content": "2"}, {"role": "user", "content": "go on"}])
        self.assertEqual([m["role"] for m in body["messages"]], ["user", "assistant", "user"])
        self.assertEqual(body["messages"][1]["content"], content)
        self.assertEqual([x["type"] for x in body["messages"][2]["content"]], ["tool_result", "tool_result", "text"])
        self.assertEqual(sum("cache_control" in x for m in body["messages"] for x in m["content"]), 1)

    def test_malformed_tool_calls_are_a_provider_error(self):
        for calls in ([{}], ["x"], [{"id": 1, "function": {"name": "a", "arguments": "{}"}}],
                      [{"id": "", "function": {"name": "a", "arguments": "{}"}}],
                      [{"id": "c1", "function": {"name": "", "arguments": "{}"}}]):
            with self.subTest(calls=calls), self.assertRaises(ModelError):
                self.send("openai-compatible", {"choices": [{"message": {"tool_calls": calls}}]}, [])

    def test_openai_merges_consecutive_user_messages_and_anthropic_handles_null_cache_usage(self):
        _, body = self.send("openai-compatible", {"choices": [{"message": {"content": "{}"}}]},
                            [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}])
        self.assertEqual(body["messages"], [{"role": "system", "content": "system"},
                                            {"role": "user", "content": "a\n\nb"}])
        reply, _ = self.send("anthropic", {
            "content": [{"type": "tool_use", "id": "a", "name": "file_find", "input": {}}],
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 12, "output_tokens": 5, "cache_creation_input_tokens": None,
                      "cache_read_input_tokens": None}}, [{"role": "user", "content": "diff"}])
        self.assertEqual((reply.input_tokens, reply.stop_reason, reply.tool_calls), (12, "output_limit", ()))

    def test_the_status_reaches_the_caller(self):
        with patch("codemurphy.providers.json_request", side_effect=RequestError("HTTP 400", 400)), \
                self.assertRaises(ModelError) as caught:
            call(load_config({"models": [{"id": "m", "model": "x"}]}).models[0], "s", "d", 5, key="k")
        self.assertEqual((caught.exception.status, caught.exception.retryable), (400, False))


class CommandTests(Project):
    def test_local_review_from_the_command_line(self):
        """The whole path: CLI, Git, conversation over the provider protocol, validation and report."""
        cited = {**FINDING, "citations": [{"id": "repo:1", "line": 1, "quote": "export function total(items) {"}]}
        turns = iter([("code_search", {"search_text": "function total"}), ("file_read", {"file_path": "src/total.ts"}),
                      (SUBMIT, {"findings": [cited]})])

        def request(url, *, body, **_):
            name, args = next(turns)
            return {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
                {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
        with TemporaryDirectory() as folder, patch("codemurphy.providers.json_request", side_effect=request):
            config, output = Path(folder) / "config.json", Path(folder) / "report.json"
            config.write_text(json.dumps({"models": [{"id": "m", "model": "x", "base_url": "http://localhost:1/v1",
                                                      "api_key_env": None}], "context": {"explore": True}}))
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
                code = main(["review", "--repo", str(self.root), "--base", self.base, "--config", str(config),
                             "--format", "json", "--output", str(output)])
            self.assertEqual((code, errors.getvalue()), (0, ""))
            report = json.loads(output.read_text())
        self.assertEqual(report["findings"][0]["citations"][0]["path"], "src/total.ts")
        self.assertEqual(report["models"]["m"]["exploration"]["tool_calls"], {"code_search": 1, "file_read": 1})

    def github(self, fetch):
        """Run `codemurphy github` with a fake API; `fetch` replaces the repository download."""
        api = FakeGitHub({PREFIX: pull(), PREFIX + "/files?per_page=100&page=1": [changed()]})
        reply = Reply('{"findings": []}', 1, 1)
        with TemporaryDirectory() as folder, patch("codemurphy.cli.GitHub", return_value=api), \
                patch("codemurphy.cli.github_repository", side_effect=fetch), \
                patch("codemurphy.cli.run_review", side_effect=lambda *a, **k: run_review(
                    *a, provider=lambda *x, **y: self.sent.append(y) or reply, **k)):
            self.sent = []
            config, output = Path(folder) / "config.json", Path(folder) / "report.json"
            config.write_text(json.dumps({"models": [{"id": "m", "model": "x", "api_key_env": None}],
                                          "context": {"explore": True}}))
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                code = main(["github", "--repo", REPO, "--pr", "5", "--config", str(config), "--format", "json",
                             "--output", str(output)])
            return code, json.loads(output.read_text())

    def test_github_review_explores_the_head_and_cleans_up(self):
        events = []

        @contextmanager
        def fetch(repo, commit, files, config, token):
            events.append((repo, commit, [f.path for f in files]))
            yield Repository(self.root, self.head, files, config, repo)
            events.append("closed")
        code, report = self.github(fetch)
        self.assertEqual((code, events), (0, [(REPO, HEAD, ["x.py"]), "closed"]))
        self.assertIn("tools", self.sent[0])
        self.assertEqual(report["warnings"], [])

    def test_a_failed_fetch_leaves_the_diff_review(self):
        code, report = self.github(GitError("offline"))
        self.assertEqual((code, report["models"]["m"]["failed_requests"]), (0, 0))
        self.assertNotIn("tools", self.sent[0])
        self.assertIn("could not be fetched", report["warnings"][0])
