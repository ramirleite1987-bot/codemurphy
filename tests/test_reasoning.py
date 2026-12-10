import unittest
from unittest.mock import patch

from codemurphy.config import ConfigError, load_config
from codemurphy.providers import call
from codemurphy.review import config_fingerprint, reviewer_metadata

REPLY = {"choices": [{"message": {"content": '{"findings":[]}'}}],
         "usage": {"prompt_tokens": 8, "completion_tokens": 4}}


def config(**model):
    return load_config({"models": [{"id": "m", "model": "example/reviewer", **model}]})


class ReasoningEffortTests(unittest.TestCase):
    def body(self, **model):
        env = {"OPENROUTER_API_KEY": "synthetic-review-key"} if model.get("provider") == "openrouter" else {}
        if model.get("provider") != "openrouter":
            model.setdefault("api_key_env", None)
            model.setdefault("base_url", "http://127.0.0.1:9/v1")
        with patch.dict("os.environ", env), patch("codemurphy.providers.json_request", return_value=REPLY) as request:
            call(config(**model).models[0], "system", "synthetic diff", 5)
        return request.call_args.kwargs["body"]

    def test_openrouter_sends_effort_and_excludes_reasoning_text(self):
        body = self.body(provider="openrouter", reasoning_effort="low")
        self.assertEqual(body["reasoning"], {"effort": "low", "exclude": True})
        self.assertEqual(body["provider"]["require_parameters"], True)
        self.assertNotIn("reasoning_effort", body)

    def test_compatible_endpoint_uses_the_chat_completions_field(self):
        body = self.body(reasoning_effort="minimal")
        self.assertEqual(body["reasoning_effort"], "minimal")
        self.assertNotIn("reasoning", body)

    def test_unset_effort_sends_nothing(self):
        for provider in ("openrouter", "openai-compatible"):
            with self.subTest(provider=provider):
                body = self.body(provider=provider)
                self.assertNotIn("reasoning", body)
                self.assertNotIn("reasoning_effort", body)

    def test_invalid_values_and_anthropic_are_rejected(self):
        for bad in ("extreme", "", 1, True):
            with self.subTest(value=bad), self.assertRaises(ConfigError):
                config(provider="openrouter", reasoning_effort=bad)
        with self.assertRaises(ConfigError):
            config(provider="anthropic", api_key_env=None, reasoning_effort="low")

    def test_fingerprint_changes_only_when_effort_is_set(self):
        plain = config(provider="openrouter")
        self.assertNotIn("reasoning_effort", reviewer_metadata(plain)["m"])
        low = config(provider="openrouter", reasoning_effort="low")
        high = config(provider="openrouter", reasoning_effort="high")
        self.assertEqual(reviewer_metadata(low)["m"]["reasoning_effort"], "low")
        self.assertEqual(len({config_fingerprint(c) for c in (plain, low, high)}), 3)


if __name__ == "__main__":
    unittest.main()
