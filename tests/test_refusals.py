"""A refused model request says why, from the provider's answer to the notice on the PR and the panel."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from codemurphy import __version__, runs
from codemurphy.config import load_config
from codemurphy.diff import parse_patch
from codemurphy.http import RequestError, json_request
from codemurphy.providers import ModelError, call
from codemurphy.render import notice_reasons
from codemurphy.review import run_review
import test_action_warnings
import test_fast_review

PRIVATE = "private-detail"
# As documented in https://opencode.ai/docs/console/go/
NO_PLAN = {"type": "error", "error": {"type": "EntitlementError", "message": "OpenCode Go subscription required."}}
# As quoted in https://github.com/anomalyco/opencode/issues/39845
REGION = {"type": "error", "error": {"type": "RegionError", "message": "The latest version of this model is only available "
                                                                       "hosted in China and requires explicit opt in"}}
# As shown in https://blog.cloudflare.com/rfc-9457-agent-error-pages/
FIREWALL = {"title": "Error 1010: Access denied", "status": 403, "error_code": 1010, "cloudflare_error": True}
REFUSALS = {"plan": (NO_PLAN, "HTTP 403: the account has no active plan for this model", "sem plano ativo no provedor",
                     "no active plan with the provider"),
            "region": (REGION, "HTTP 403: the account does not allow the region that hosts this model",
                       "região do modelo não liberada no provedor", "the provider account does not allow the model's region"),
            "firewall": (FIREWALL, "HTTP 403: a firewall in front of the provider blocked the request",
                         "chamada barrada pelo firewall do provedor", "blocked by the provider's firewall")}


def body(answer, **json_format):
    return json.dumps({**answer, "workspace": PRIVATE}, **json_format).encode()


class ProviderAnswerTests(TestCase):
    serve = test_fast_review.EmptyResponseTests.serve

    def model(self, url="http://127.0.0.1:9"):
        return load_config({"models": [{"id": "m", "model": "fixture", "api_key_env": None, "base_url": url}]})

    def refused(self, status, content):
        with self.assertRaises(ModelError) as caught:
            call(self.model(self.serve(status, content)).models[0], "s", "{}", 5)
        return caught.exception

    def test_each_known_refusal_is_named_without_the_answer_of_the_provider(self):
        for kind, (answer, expected, _, _) in REFUSALS.items():
            for style in ({}, {"separators": (",", ":")}, {"indent": 2}):
                with self.subTest(kind=kind, style=style):
                    error = self.refused(403, body(answer, **style))
                    self.assertEqual((str(error), error.status, error.retryable), (expected, 403, False))

    def test_the_type_or_the_text_of_a_region_refusal_is_enough(self):
        for changed in ({"type": "error"}, {"message": "Another text"}):
            with self.subTest(changed=changed):
                error = self.refused(403, body({"error": {**REGION["error"], **changed}}))
                self.assertEqual(str(error), REFUSALS["region"][1])

    def test_a_refusal_for_another_reason_stays_a_plain_403(self):
        for answer in ({"error": {"type": "EntitlementError", "message": "Another reason"}}, {"error": "forbidden"}):
            with self.subTest(answer=answer):
                self.assertEqual(str(self.refused(403, body(answer))), "HTTP 403")

    def test_the_words_of_a_refusal_mean_nothing_in_another_status(self):
        for status in (400, 500):
            with self.subTest(status=status), self.assertRaises(RequestError) as caught:
                json_request(self.serve(status, body(NO_PLAN)), method="POST", body={})
            self.assertEqual((str(caught.exception), caught.exception.reason), (f"HTTP {status}", None))

    def test_the_reason_reaches_the_pr_and_the_panel(self):
        for kind, (answer, error, portuguese, english) in REFUSALS.items():
            report = run_review(self.model(self.serve(403, body(answer))), [parse_patch("a.py", "@@ -0,0 +1 @@\n+a = 1")],
                                provider=call)
            with self.subTest(kind=kind):
                self.assertEqual(report["models"]["m"]["errors"], [error])
                self.assertEqual(notice_reasons(report, "Português do Brasil"),
                                 [f"1 de 1 chamadas ao modelo falharam: {portuguese}."])
                self.assertEqual(notice_reasons(report), [f"1 of 1 model requests failed: {english}."])
                [line] = test_action_warnings.annotations(report)
                self.assertIn(f"m: 1/1 model requests failed ({error})", line)
                self.assertEqual(runs.diagnose(line)[0], kind)
                self.assertNotIn(PRIVATE, json.dumps([report, line]))

    def test_every_provider_knows_who_is_calling(self):
        # Without it Python sends "Python-urllib", which some firewalls block by name.
        for provider in ("openai-compatible", "anthropic", "openrouter", "cline", "opencode-go"):
            config = load_config({"models": [{"id": "m", "provider": provider, "model": "x"}]})
            with self.subTest(provider=provider), patch("codemurphy.providers.json_request", return_value={}) as request:
                with self.assertRaises(ModelError):
                    call(config.models[0], "s", "{}", 5, key="fixture")
                self.assertEqual(request.call_args.kwargs["headers"]["User-Agent"], "codemurphy/" + __version__)


class NoticeCauseTests(TestCase):
    def reason(self, *errors, language="Português", **report):
        [reason] = notice_reasons({"models": {"m": {"requests": 4, "failed_requests": 2, "errors": list(errors)}}, **report},
                                  language)
        return reason

    def test_each_known_error_has_its_cause(self):
        for error, expected in (
                ("HTTP 401", "chave do provedor recusada"), ("HTTP 403", "chave do provedor recusada"),
                ("Missing environment variable OPENCODE_API_KEY", "falta a chave do provedor"),
                ("HTTP 402", "sem créditos no provedor"), ("HTTP 404", "modelo não encontrado"),
                ("HTTP 400", "pedido recusado pelo provedor"), ("HTTP 422", "pedido recusado pelo provedor"),
                ("HTTP 429 (after 5 retries)", "limite de uso do provedor"),
                ("HTTP 503 (after a retry)", "falha no provedor de IA"),
                ("The provider did not answer within the timeout", "tempo esgotado ou falha de rede"),
                ("Model response reached its output token limit", "o modelo ficou sem tokens de saída"),
                ("Malformed review JSON", "resposta do modelo fora do formato")):
            with self.subTest(error=error):
                self.assertEqual(self.reason(error), f"2 de 4 chamadas ao modelo falharam: {expected}.")

    def test_different_causes_are_listed_once_each(self):
        self.assertEqual(self.reason("HTTP 500", "HTTP 503 (after a retry)", "HTTP 401", language="English"),
                         "2 of 4 model requests failed: failure at the AI provider; the provider refused the key.")

    def test_the_text_of_an_unknown_error_stays_out(self):
        self.assertEqual(self.reason("provider detail"), "2 de 4 chamadas ao modelo falharam.")
        self.assertEqual(self.reason("provider detail", "HTTP 401"),
                         "2 de 4 chamadas ao modelo falharam: chave do provedor recusada.")

    def test_causes_of_the_workflow_are_not_blamed_for_a_model_request(self):
        self.assertEqual(self.reason("no space left on device"), "2 de 4 chamadas ao modelo falharam.")

    def test_a_second_reviewer_that_failed_is_told_apart(self):
        report = {"models": {}, "verification": {"requests": 3, "failed_requests": 1, "errors": ["HTTP 402"]}}
        self.assertEqual(notice_reasons(report, "Português", fallback="x"),
                         ["1 de 3 chamadas ao segundo revisor falharam: sem créditos no provedor."])
        self.assertEqual(notice_reasons(report, fallback="x"),
                         ["1 of 3 requests to the second reviewer failed: no credits left with the provider."])


if __name__ == "__main__":
    main()
