import json
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from unittest import TestCase
from unittest.mock import patch

from codemurphy.changelog import (decide, find_line, fingerprint, load_rules, problems, run, write_line)
from codemurphy.config import ConfigError
from codemurphy.providers import ModelError, Reply

PT_WORDS = ["o", "a", "os", "as", "de", "do", "da", "que", "para", "com", "em", "no", "na", "não", "um", "uma",
            "e", "é", "agora", "passa", "quando", "mais", "sem", "pelo", "pela"]
EN_WORDS = ["the", "and", "is", "of", "to", "in", "for", "with", "when", "now", "by", "on", "it", "not"]
SECTION = {
    "marker": "Histórico:",
    "none": "nenhum",
    "language": "Brazilian Portuguese",
    "required_types": ["feat", "fix", "perf", "refactor"],
    "min_words": 6,
    "language_words": PT_WORDS,
    "foreign_words": EN_WORDS,
    "forbidden": [r"(?i)\bPR\s*#?\d+", r"#\d+", r"\bLEA-\d+\b", r"\bADR\s*\d+\b", r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"],
}
RULES = load_rules({"changelog": SECTION})
GOOD = "O e-mail de WhatsApp fora do ar só sai depois de 5 minutos sem conexão."


def answer(text=GOOD, *, internal=False, keep=False, reason="faltava a linha"):
    return {"internal": internal, "keep": keep, "text": text, "reason": reason}


class RulesTests(TestCase):
    def test_no_section_means_no_check(self):
        self.assertIsNone(load_rules({"models": []}))

    def test_marker_needs_a_colon_and_patterns_compile(self):
        with self.assertRaises(ConfigError):
            load_rules({"changelog": {"marker": "Histórico"}})
        with self.assertRaises(ConfigError):
            load_rules({"changelog": {"forbidden": ["("]}})
        with self.assertRaises(ConfigError):
            load_rules({"changelog": {"unknown": 1}})


class LineTests(TestCase):
    def test_finds_the_line_in_any_list_or_bold_form(self):
        self.assertEqual(find_line(f"Texto\n\nHistórico: {GOOD}\n", RULES), GOOD)
        self.assertEqual(find_line(f"- **Historico:** {GOOD}", RULES), GOOD)
        self.assertIsNone(find_line("Sem linha nenhuma", RULES))

    def test_only_a_pr_number_is_refused(self):
        found = problems("PR #444", "feat(x): y", RULES)
        self.assertTrue(any("words" in f for f in found))
        self.assertTrue(any("PR #444" in f for f in found))

    def test_english_or_technical_text_is_refused(self):
        found = problems("The worker now waits five minutes before it sends the alert", "feat(x): y", RULES)
        self.assertIn("it does not read as Brazilian Portuguese", found)
        found = problems("O worker lê WHATSAPP_DOWN_GRACE_MS para esperar a queda", "feat(x): y", RULES)
        self.assertTrue(any("WHATSAPP_DOWN_GRACE_MS" in f for f in found))

    def test_missing_line_matters_only_for_user_facing_types(self):
        self.assertTrue(problems(None, "feat(alertas): y", RULES))
        self.assertEqual(problems(None, "ci: faster jobs", RULES), [])
        self.assertEqual(problems("nenhum", "feat(db): table", RULES), [])
        self.assertEqual(problems(GOOD, "feat(alertas): y", RULES), [])

    def test_write_replaces_the_line_once_and_marks_it(self):
        body = "Resumo\n\nHistórico: PR #444\n\nMais texto"
        written = write_line(body, GOOD, RULES)
        self.assertEqual(find_line(written, RULES), GOOD)
        self.assertNotIn("PR #444", written)
        self.assertIn("Mais texto", written)
        self.assertIn(f"<!-- codemurphy-changelog: {fingerprint(GOOD)} -->", written)
        again = write_line(written, "Outra frase para quem usa o sistema todos os dias.", RULES)
        self.assertEqual(again.count("codemurphy-changelog"), 1)

    def test_write_appends_when_the_body_has_no_line(self):
        self.assertTrue(write_line("Resumo", GOOD, RULES).startswith(f"Resumo\n\nHistórico: {GOOD}\n"))


class DecideTests(TestCase):
    def test_without_a_model_a_missing_line_fails(self):
        status, text, found = decide("feat(alertas): x", "Corpo sem linha", RULES)
        self.assertEqual((status, text), ("fail", None))
        self.assertIn("Histórico:", found[0])

    def test_without_a_model_a_good_line_passes(self):
        self.assertEqual(decide("feat(a): x", f"Histórico: {GOOD}", RULES)[0], "ok")

    def test_the_model_writes_a_missing_line(self):
        status, text, _ = decide("feat(alertas): x", "Corpo", RULES, model_answer=answer())
        self.assertEqual((status, text), ("write", GOOD))

    def test_the_model_corrects_a_bad_line(self):
        status, text, _ = decide("feat(a): x", "Histórico: PR #444", RULES, model_answer=answer())
        self.assertEqual((status, text), ("write", GOOD))

    def test_the_model_rewrites_a_valid_but_wrong_line(self):
        body = "Histórico: A tela de contratos agora mostra a data de assinatura do cliente."
        status, text, _ = decide("feat(a): x", body, RULES, model_answer=answer(reason="descrevia outra tela"))
        self.assertEqual((status, text), ("write", GOOD))

    def test_a_kept_line_is_left_alone(self):
        status, _, _ = decide("feat(a): x", f"Histórico: {GOOD}", RULES, model_answer=answer(keep=True))
        self.assertEqual(status, "ok")

    def test_an_internal_change_gets_the_none_value(self):
        status, text, _ = decide("feat(db): table", "Corpo", RULES, model_answer=answer("", internal=True))
        self.assertEqual((status, text), ("write", "nenhum"))

    def test_a_bad_model_proposal_never_replaces_a_good_line(self):
        status, _, _ = decide("feat(a): x", f"Histórico: {GOOD}", RULES, model_answer=answer("PR #1"))
        self.assertEqual(status, "ok")
        status, _, found = decide("feat(a): x", "Corpo", RULES, model_answer=answer("The worker waits"))
        self.assertEqual(status, "fail")
        self.assertTrue(any("proposal was refused" in f for f in found))


CONFIG = {"models": [{"id": "m", "provider": "cline", "model": "cline-pass/x", "json_schema": True}],
          "primary": "m", "changelog": SECTION}


class FakeApi:
    def __init__(self, body, title="feat(alertas): alerta depois de 5 minutos (ADR 0219)"):
        self.pull = {"state": "open", "title": title, "body": body,
                     "base": {"ref": "main", "sha": "a" * 40}, "head": {"sha": "b" * 40}}
        self.patched = None

    def request(self, path, body=None, *, method=None):
        if method == "PATCH":
            self.patched = body["body"]
            return {}
        if path.endswith("/files?per_page=100"):
            return [{"filename": "packages/domain/src/whatsapp.ts", "patch": "@@ -1 +1 @@\n-a\n+b"}]
        return self.pull

    def blob(self, repo, commit, path, limit=0):
        return json.dumps(CONFIG).encode()


def args(**kwargs):
    return Namespace(repo="o/r", pr=444, trusted_base="main", config_path=".codemurphy.json",
                     publish=True, summary=None, **kwargs)


class RunTests(TestCase):
    def run_with(self, api, reply=None, error=None, key="k"):
        env = {"GITHUB_TOKEN": "t", "CLINE_API_KEY": key}
        def fake_call(*_a, **_k):
            if error:
                raise error
            return Reply(json.dumps(reply), 1, 1)
        with patch.dict("os.environ", env, clear=True), patch("codemurphy.changelog.GitHub", return_value=api), \
                patch("codemurphy.changelog.call", side_effect=fake_call) as called, redirect_stdout(StringIO()):
            return run(args()), called

    def test_writes_the_missing_line_into_the_pr_body(self):
        api = FakeApi("Resumo técnico")
        code, _ = self.run_with(api, reply=answer())
        self.assertEqual(code, 0)
        self.assertEqual(find_line(api.patched, RULES), GOOD)

    def test_a_line_it_wrote_is_not_sent_to_the_model_again(self):
        api = FakeApi(write_line("Resumo", GOOD, RULES))
        code, called = self.run_with(api, reply=answer("outra"))
        self.assertEqual(code, 0)
        called.assert_not_called()
        self.assertIsNone(api.patched)

    def test_fails_when_the_model_is_down_and_the_line_is_missing(self):
        api = FakeApi("Resumo")
        code, _ = self.run_with(api, error=ModelError("503"))
        self.assertEqual(code, 1)
        self.assertIsNone(api.patched)

    def test_without_the_key_a_good_line_still_passes(self):
        code, called = self.run_with(FakeApi(f"Histórico: {GOOD}"), key="")
        self.assertEqual(code, 0)
        called.assert_not_called()

    def test_without_publish_a_needed_rewrite_fails_the_check(self):
        api = FakeApi("Resumo")
        with patch.dict("os.environ", {"GITHUB_TOKEN": "t", "CLINE_API_KEY": "k"}, clear=True), \
                patch("codemurphy.changelog.GitHub", return_value=api), \
                patch("codemurphy.changelog.call", return_value=Reply(json.dumps(answer()), 1, 1)), \
                redirect_stdout(StringIO()):
            a = args()
            a.publish = False
            self.assertEqual(run(a), 1)
        self.assertIsNone(api.patched)
