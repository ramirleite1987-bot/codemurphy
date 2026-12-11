import unittest
from pathlib import Path
from unittest.mock import patch

from codemurphy.config import ConfigError, load_config
from codemurphy.providers import ModelError, call


class ClineTests(unittest.TestCase):
    def model(self, **overrides):
        return load_config({"models": [{"id": "pass", "provider": "cline",
                                        "model": "cline-pass/deepseek-v4.1-flash", **overrides}]}).models[0]

    def test_uses_the_cline_api_with_the_openai_response_header(self):
        with patch.dict("os.environ", {"CLINE_API_KEY": "synthetic-review-key"}), \
             patch("codemurphy.providers.json_request") as request:
            request.return_value = {
                "model": "cline-pass/deepseek-v4.1-flash",
                "choices": [{"message": {"content": '{"findings":[]}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 4},
            }
            reply = call(self.model(reasoning_effort="low"), "system", "synthetic diff", 5)
        self.assertEqual(reply.content, '{"findings":[]}')
        (url,), kwargs = request.call_args
        self.assertEqual(url, "https://api.cline.bot/api/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer synthetic-review-key")
        self.assertEqual(kwargs["headers"]["X-Response-Format"], "openai")
        self.assertEqual(kwargs["body"]["model"], "cline-pass/deepseek-v4.1-flash")
        self.assertEqual(kwargs["body"]["reasoning_effort"], "low")
        self.assertNotIn("provider", kwargs["body"])

    def test_rejects_another_host_and_missing_auth_before_network(self):
        with self.assertRaises(ConfigError):
            self.model(base_url="https://example.test/v1")
        with self.assertRaises(ConfigError):
            self.model(api_key_env=None)
        with patch.dict("os.environ", {"CLINE_API_KEY": ""}), \
             patch("codemurphy.providers.json_request") as request:
            with self.assertRaisesRegex(ModelError, "CLINE_API_KEY"):
                call(self.model(), "system", "synthetic diff", 5)
            request.assert_not_called()

    def test_cline_key_cannot_be_sent_to_another_compatible_gateway(self):
        with self.assertRaisesRegex(ConfigError, "dedicated API key"):
            load_config({"models": [{"id": "x", "provider": "openai-compatible", "model": "m",
                                     "base_url": "https://example.test/v1", "api_key_env": "CLINE_API_KEY"}]})

    def test_other_providers_do_not_send_the_cline_header(self):
        cfg = load_config({"models": [{"id": "x", "provider": "openrouter", "model": "a/b"}]}).models[0]
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), \
             patch("codemurphy.providers.json_request") as request:
            request.return_value = {"choices": [{"message": {"content": "{}"}}], "usage": {}}
            call(cfg, "system", "diff", 5)
        self.assertNotIn("X-Response-Format", request.call_args.kwargs["headers"])

    def test_action_and_base_config_accept_the_cline_key(self):
        action = Path(__file__).resolve().parents[1].joinpath("action.yml").read_text()
        self.assertIn("cline-api-key:", action)
        self.assertIn("CLINE_API_KEY: '${{ inputs.cline-api-key }}'", action)
        cli = Path(__file__).resolve().parents[1].joinpath("codemurphy", "cli.py").read_text()
        self.assertIn('"CLINE_API_KEY"', cli)


if __name__ == "__main__":
    unittest.main()
