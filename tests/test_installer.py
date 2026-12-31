import base64
from http import HTTPStatus
import json
import unittest

from codemurphy import __version__, installer, panel, sealedbox
from codemurphy.config import load_config
from codemurphy.http import RequestError

REPO = "acme/api"
SHA = "b" * 40
RELEASE = {"sha": SHA, "version": "0.9.0"}
RECIPIENT_SECRET = bytes(range(32))


class SealedBoxTests(unittest.TestCase):
    def test_x25519_rfc7748_vector(self):
        scalar = bytes.fromhex("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4")
        point = bytes.fromhex("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")
        self.assertEqual(sealedbox.x25519(scalar, point).hex(),
                         "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552")

    def test_opens_a_box_sealed_by_libsodium(self):
        # Produced with PyNaCl (libsodium) SealedBox for the public key of bytes(range(32)).
        self.assertEqual(sealedbox.public_key(RECIPIENT_SECRET).hex(),
                         "8f40c5adb68f25624ae5b214ea767a6ec94d829d3d7b5e1ad1ba6f3e2138285f")
        sealed = bytes.fromhex("81c3621ad0e977b3833335c0ca2c82451e41e3d7ad55f99ca464b132ca9ada69bc4201a863d45601"
                               "b9ca7177c3a88dab2ee555a70768d2153f0055d856")
        self.assertEqual(sealedbox.seal_open(sealed, RECIPIENT_SECRET), b"sk-test-chave")

    def test_round_trip_and_tamper(self):
        public = sealedbox.public_key(RECIPIENT_SECRET)
        for message in ("", "x", "chave-ção" * 50, "-----BEGIN RSA PRIVATE KEY-----\n" + "A" * 1600):
            sealed = sealedbox.seal(message, public)
            self.assertEqual(len(sealed), 48 + len(message.encode()))
            self.assertEqual(sealedbox.seal_open(sealed, RECIPIENT_SECRET), message.encode())
        broken = bytearray(sealedbox.seal("secret", public))
        broken[-1] ^= 1
        with self.assertRaises(ValueError):
            sealedbox.seal_open(bytes(broken), RECIPIENT_SECRET)

    def test_each_seal_uses_a_fresh_ephemeral_key(self):
        public = sealedbox.public_key(RECIPIENT_SECRET)
        self.assertNotEqual(sealedbox.seal("same", public), sealedbox.seal("same", public))

    def test_cross_check_with_pynacl_when_installed(self):
        try:
            from nacl.public import PrivateKey, SealedBox
        except ImportError:
            self.skipTest("PyNaCl not installed")
        key = PrivateKey.generate()
        sealed = sealedbox.seal("sk-live-123", bytes(key.public_key))
        self.assertEqual(SealedBox(key).decrypt(sealed), b"sk-live-123")


def options(**changes):
    base = {"repo": REPO, "primary": {"preset": "openai-mini"}}
    base.update(changes)
    return installer.normalize(base)


class OptionsTests(unittest.TestCase):
    def test_defaults_are_observation_on_github_runners(self):
        opts = options()
        config = installer.build_config(opts)
        self.assertEqual(config["workflow"], {"runner": "github"})
        self.assertEqual(config["primary"], "reviewer")
        self.assertEqual(config["models"][0]["api_key_env"], "OPENAI_API_KEY")
        self.assertEqual(config["review"]["language"], "Português do Brasil")
        load_config(config)  # the Action accepts it

    def test_publish_approval_and_single_model_turns_off_the_verifier_requirement(self):
        config = installer.build_config(options(publish=True, review_mode="approve-reject",
                                                approval={"min_score": 85}, runner="vps-review"))
        self.assertEqual(config["workflow"], {"runner": "vps-review", "publish": True,
                                              "review_mode": "approve-reject"})
        self.assertEqual(config["review"]["approval"], {"min_score": 85, "require_verifier": False})
        self.assertEqual(load_config(config).approval.min_score, 85)

    def test_verifier_keeps_the_verifier_requirement(self):
        config = installer.build_config(options(verifier={"preset": "anthropic-sonnet"}, approval={}))
        self.assertEqual(config["review"]["verify_with"], "verifier")
        self.assertEqual(config["review"]["approval"], {"min_score": 80})
        self.assertNotIn("reasoning_effort", config["models"][1])
        self.assertEqual(len(load_config(config).models), 2)

    def test_cline_preset_brings_the_settings_that_work(self):
        config = installer.build_config(options(primary={"preset": "cline-deepseek"}))
        model = config["models"][0]
        self.assertEqual((model["provider"], model["api_key_env"], model["max_output_tokens"]),
                         ("cline", "CLINE_API_KEY", 64000))
        self.assertEqual((config["review"]["chunk_chars"], config["review"]["timeout"]), (3000, 300))
        load_config(config)

    def test_custom_model_and_preset_of_another_provider(self):
        opts = options(primary={"preset": "openai-mini", "provider": "openrouter", "model": "google/gemini-3-pro"})
        self.assertEqual(opts["primary"], {"provider": "openrouter", "model": "google/gemini-3-pro",
                                           "api_key_env": "OPENROUTER_API_KEY"})

    def test_rejects_bad_input(self):
        bad = [
            {"repo": "nope"}, {"primary": {"preset": "unknown"}}, {"primary": {"provider": "x", "model": "m"}},
            {"primary": {"provider": "openai-compatible", "model": "bad model"}}, {"runner": "laptop"},
            {"review_mode": "merge"}, {"approval": {"min_score": 101}}, {"approval": {"penalties": {}}},
            {"telemetry": {"enabled": True, "host": "http://posthog.local"}}, {"publish": "yes"},
            {"secrets": {"GITHUB_TOKEN": "x"}}, {"secrets": {"ANTHROPIC_API_KEY": "x"}},
            {"secrets": {"OPENAI_API_KEY": "a\x00b"}}, {"extra": 1},
        ]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(installer.InstallError):
                options(**change)

    def test_empty_secrets_are_ignored_and_values_trimmed(self):
        opts = options(secrets={"OPENAI_API_KEY": "  sk-1  ", "POSTHOG_PROJECT_KEY": ""})
        self.assertEqual(opts["secrets"], {"OPENAI_API_KEY": "sk-1"})


class WorkflowTests(unittest.TestCase):
    def render(self, **changes):
        return installer.render_workflow(options(**changes), RELEASE, "main")

    def test_every_codemurphy_use_is_pinned_with_the_version_comment(self):
        text = self.render()
        uses = [line.split("uses:", 1)[1].strip() for line in text.splitlines()
                if line.strip().removeprefix("- ").startswith("uses:")]
        ours = [u for u in uses if u.startswith(installer.ACTION_REPO)]
        self.assertEqual(len(ours), 3)
        for use in ours:
            self.assertRegex(use, r"^ramirleite1987-bot/codemurphy(/settings)?@[a-f0-9]{40} # v0\.9\.0$")
        self.assertTrue(all("@" in u and "# v" in u for u in uses))

    def test_keys_and_telemetry_follow_the_options(self):
        text = self.render(verifier={"preset": "anthropic-sonnet"},
                           telemetry={"enabled": True, "host": "https://eu.i.posthog.com"})
        self.assertIn("openai-api-key: ${{ secrets.OPENAI_API_KEY }}", text)
        self.assertIn("anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}", text)
        self.assertIn("posthog-api-key: ${{ secrets.POSTHOG_PROJECT_KEY }}", text)
        self.assertIn("posthog-host: 'https://eu.i.posthog.com'", text)
        plain = self.render()
        self.assertNotIn("posthog", plain)
        self.assertNotIn("anthropic-api-key", plain)

    def test_branch_is_quoted_and_used_as_trusted_base(self):
        text = installer.render_workflow(options(), RELEASE, "release/2026's")
        self.assertIn("branches: ['release/2026''s']", text)
        self.assertEqual(text.count("trusted-base: 'release/2026''s'"), 3)

    def test_yaml_parses_to_the_expected_jobs(self):
        try:
            from ruamel.yaml import YAML
        except ImportError:
            self.skipTest("ruamel.yaml not installed")
        data = YAML(typ="safe").load(self.render(primary={"preset": "cline-deepseek"},
                                                 telemetry={"enabled": True}))
        self.assertEqual(set(data["jobs"]), {"settings", "static", "review"})
        step = data["jobs"]["review"]["steps"][2]
        self.assertEqual(step["with"]["cline-api-key"], "${{ secrets.CLINE_API_KEY }}")
        self.assertEqual(step["with"]["posthog-host"], "https://us.i.posthog.com")
        self.assertEqual(data["on"]["pull_request_target"]["branches"], ["main"])

    def test_public_repositories_use_pull_request_and_private_ones_pull_request_target(self):
        try:
            from ruamel.yaml import YAML
        except ImportError:
            self.skipTest("ruamel.yaml not installed")
        private = YAML(typ="safe").load(self.render())
        public = YAML(typ="safe").load(installer.render_workflow(options(), RELEASE, "main", public=True))
        self.assertEqual(set(private["on"]), {"pull_request_target"})
        self.assertEqual(set(public["on"]), {"pull_request"})
        self.assertEqual(public["on"]["pull_request"]["branches"], ["main"])
        # Fork PRs stay out: on pull_request they would bring their own workflow file.
        self.assertIn("head.repo.full_name == github.repository", public["jobs"]["settings"]["if"])

    def test_settings_job_runs_where_the_install_chose(self):
        try:
            from ruamel.yaml import YAML
        except ImportError:
            self.skipTest("ruamel.yaml not installed")
        for runner, expected in (("github", "ubuntu-latest"), ("vps", ["self-hosted", "linux", "x64", "vps"]),
                                 ("vps-review", ["self-hosted", "linux", "x64", "vps"])):
            with self.subTest(runner=runner):
                data = YAML(typ="safe").load(self.render(runner=runner))
                self.assertEqual(data["jobs"]["settings"]["runs-on"], expected)

    def test_rejects_an_invalid_release_or_slug(self):
        with self.assertRaises(installer.InstallError):
            installer.render_workflow(options(), {"sha": "main", "version": "0.9.0"}, "main")
        with self.assertRaises(installer.InstallError):
            installer.render_workflow(options(), RELEASE, "main", app_slug="Bad Slug")


class Fake:
    """GitHub REST stand-in for the installer: one target repository plus the CodeMurphy tags."""

    def __init__(self, files=(), tags=None, secrets=(), variables=None, fail=()):
        self.files = set(files)
        self.tags = tags if tags is not None else [{"name": "v0.9.0", "commit": {"sha": SHA}},
                                                   {"name": "v0.6.1", "commit": {"sha": "c" * 40}}]
        self.secrets = set(secrets)
        self.variables = dict(variables or {})
        self.fail = set(fail)
        self.calls = []
        self.token = "ghs_panel"
        self.private = True

    def call(self, path, method="GET", body=None):
        self.calls.append((method, path, body))
        if (method, path) in self.fail:
            raise panel.PanelError("GitHub HTTP 403", HTTPStatus.BAD_GATEWAY)
        if path.startswith(f"/repos/{installer.ACTION_REPO}/tags"):
            return self.tags
        if path == f"/repos/{REPO}":
            return {"default_branch": "main", "private": self.private, "permissions": {"push": True, "admin": True}}
        if "/contents/" in path and method == "GET":
            name = path.split("/contents/")[1].split("?")[0]
            if name in self.files:
                return {"sha": "f" * 40}
            raise panel.PanelError("Not found", HTTPStatus.NOT_FOUND)
        if path.endswith("/actions/secrets/public-key"):
            return {"key_id": "kid-1", "key": base64.b64encode(sealedbox.public_key(RECIPIENT_SECRET)).decode()}
        if "/actions/secrets/" in path and method == "GET":
            if path.rsplit("/", 1)[1] in self.secrets:
                return {}
            raise panel.PanelError("Not found", HTTPStatus.NOT_FOUND)
        if "/actions/variables/" in path and method == "GET":
            name = path.rsplit("/", 1)[1]
            if name in self.variables:
                return {"name": name, "value": self.variables[name]}
            raise panel.PanelError("Not found", HTTPStatus.NOT_FOUND)
        if path == f"/repos/{REPO}/git/ref/heads/main":
            return {"object": {"sha": "a" * 40}}
        if path == f"/repos/{REPO}/pulls" and method == "POST":
            return {"number": 12, "html_url": f"https://github.com/{REPO}/pull/12"}
        if method in ("POST", "PUT", "PATCH"):
            return {}
        if path.startswith("/user/repos"):
            return []
        raise AssertionError(f"unexpected {method} {path}")

    def writes(self, method=None):
        return [(m, p, b) for m, p, b in self.calls if m != "GET" and (method is None or m == method)]


class ReleaseTests(unittest.TestCase):
    def test_prefers_the_panel_version_then_the_newest_with_settings(self):
        fake = Fake(tags=[{"name": "v0.8.0", "commit": {"sha": "d" * 40}}, {"name": "v0.9.0", "commit": {"sha": SHA}},
                          {"name": "v1.0.0", "commit": {"sha": "e" * 40}}, {"name": "latest", "commit": {"sha": SHA}}])
        self.assertEqual(installer.resolve_release(fake, "0.9.0"), RELEASE)
        self.assertEqual(installer.resolve_release(fake, "0.9.1"), {"sha": "e" * 40, "version": "1.0.0"})

    def test_old_tags_only_is_a_clear_error_and_settings_pin_wins(self):
        fake = Fake(tags=[{"name": "v0.6.1", "commit": {"sha": "c" * 40}}])
        with self.assertRaises(installer.InstallError) as caught:
            installer.resolve_release(fake, "0.9.0")
        self.assertIn("v0.9.0", str(caught.exception))
        self.assertEqual(installer.resolve_release(fake, "0.9.0", RELEASE), RELEASE)


class InstallTests(unittest.TestCase):
    def install(self, fake, opts=None, **kwargs):
        return installer.install(fake, opts or options(), RELEASE, now=__import__("datetime").datetime(2026, 12, 13),
                                 **kwargs)

    def test_opens_one_pull_request_with_both_files(self):
        fake = Fake()
        result = self.install(fake)
        self.assertEqual((result["number"], result["branch"]), (12, "codemurphy-panel/install-20261213-000000"))
        puts = {p.split("/contents/")[1]: b for m, p, b in fake.writes("PUT")}
        self.assertEqual(set(puts), {".github/workflows/codemurphy.yml", ".codemurphy.json"})
        self.assertTrue(all(b["branch"] == result["branch"] and "sha" not in b for b in puts.values()))
        config = json.loads(base64.b64decode(puts[".codemurphy.json"]["content"]))
        load_config(config)
        pull = [b for m, p, b in fake.writes("POST") if p.endswith("/pulls")][0]
        self.assertEqual(pull["base"], "main")
        self.assertIn("OPENAI_API_KEY", pull["body"])
        self.assertEqual(result["steps"], [])

    def test_workflow_trigger_follows_the_repository_visibility(self):
        for private, trigger in ((True, "pull_request_target:"), (False, "pull_request:")):
            with self.subTest(private=private):
                fake = Fake()
                fake.private = private
                self.install(fake)
                puts = {p.split("/contents/")[1]: b for m, p, b in fake.writes("PUT")}
                text = base64.b64decode(puts[installer.WORKFLOW_PATH]["content"]).decode()
                on = text.split("\non:\n", 1)[1].splitlines()[0].strip()
                self.assertEqual(on, trigger)

    def test_existing_workflow_needs_replace_and_existing_config_is_kept(self):
        fake = Fake(files={installer.WORKFLOW_PATH, installer.CONFIG_PATH})
        with self.assertRaises(installer.InstallError) as caught:
            self.install(fake)
        self.assertEqual(caught.exception.status, HTTPStatus.CONFLICT)
        self.assertEqual(fake.writes(), [])
        result = self.install(fake, options(replace_workflow=True))
        self.assertTrue(result["kept_config"])
        puts = [(p, b) for m, p, b in fake.writes("PUT") if "/contents/" in p]
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][1]["sha"], "f" * 40)

    def test_stores_typed_and_panel_secrets_sealed_and_the_app_variable(self):
        fake = Fake()
        opts = options(secrets={"OPENAI_API_KEY": "sk-typed"}, telemetry={"enabled": True})
        result = self.install(fake, opts, app={"slug": "codemurphy", "client_id": "Iv23abc"},
                              panel_secrets={"CODEMURPHY_APP_PRIVATE_KEY": "PEM", "POSTHOG_PROJECT_KEY": "phc_x"})
        stored = {p.rsplit("/", 1)[1]: b for m, p, b in fake.writes("PUT") if "/actions/secrets/" in p}
        self.assertEqual(set(stored), {"OPENAI_API_KEY", "POSTHOG_PROJECT_KEY", "CODEMURPHY_APP_PRIVATE_KEY"})
        for name, expected in (("OPENAI_API_KEY", b"sk-typed"), ("POSTHOG_PROJECT_KEY", b"phc_x"),
                               ("CODEMURPHY_APP_PRIVATE_KEY", b"PEM")):
            self.assertEqual(stored[name]["key_id"], "kid-1")
            sealed = base64.b64decode(stored[name]["encrypted_value"])
            self.assertEqual(sealedbox.seal_open(sealed, RECIPIENT_SECRET), expected)
        self.assertIn(("POST", f"/repos/{REPO}/actions/variables",
                       {"name": "CODEMURPHY_APP_CLIENT_ID", "value": "Iv23abc"}), fake.calls)
        self.assertTrue(all(step["ok"] for step in result["steps"]))
        self.assertNotIn("sk-typed", json.dumps(result))

    def test_copy_app_off_and_telemetry_off_copy_nothing(self):
        fake = Fake()
        result = self.install(fake, options(copy_app=False), app={"slug": "codemurphy", "client_id": "Iv23abc"},
                              panel_secrets={"CODEMURPHY_APP_PRIVATE_KEY": "PEM", "POSTHOG_PROJECT_KEY": "phc_x"})
        self.assertEqual(result["steps"], [])
        self.assertFalse(any("/actions/" in p for m, p, b in fake.writes()))

    def test_existing_variable_is_updated_and_failures_are_reported_per_step(self):
        fake = Fake(variables={"CODEMURPHY_APP_CLIENT_ID": "old"},
                    fail={("PUT", f"/repos/{REPO}/actions/secrets/OPENAI_API_KEY")})
        result = self.install(fake, options(secrets={"OPENAI_API_KEY": "sk"}), app={"client_id": "Iv23new"})
        self.assertEqual([(s["name"], s["ok"]) for s in result["steps"]],
                         [("OPENAI_API_KEY", False), ("CODEMURPHY_APP_CLIENT_ID", True)])
        self.assertIn(("PATCH", f"/repos/{REPO}/actions/variables/CODEMURPHY_APP_CLIENT_ID",
                       {"name": "CODEMURPHY_APP_CLIENT_ID", "value": "Iv23new"}), fake.calls)

    def test_without_secrets_access_every_secret_is_reported(self):
        fake = Fake(fail={("GET", f"/repos/{REPO}/actions/secrets/public-key")})
        result = self.install(fake, options(secrets={"OPENAI_API_KEY": "sk"}))
        self.assertEqual(result["steps"][0]["name"], "OPENAI_API_KEY")
        self.assertFalse(result["steps"][0]["ok"])
        self.assertEqual(result["number"], 12)  # the pull request is still open

    def test_inspect_reports_files_secrets_and_unknowns(self):
        fake = Fake(files={installer.CONFIG_PATH}, secrets={"CLINE_API_KEY"},
                    fail={("GET", f"/repos/{REPO}/actions/secrets/POSTHOG_PROJECT_KEY")})
        data = installer.inspect(fake, REPO)
        self.assertEqual((data["workflow_exists"], data["config_exists"]), (False, True))
        self.assertTrue(data["secrets"]["CLINE_API_KEY"])
        self.assertFalse(data["secrets"]["OPENAI_API_KEY"])
        self.assertIsNone(data["secrets"]["POSTHOG_PROJECT_KEY"])
        self.assertFalse(data["variables"]["CODEMURPHY_APP_CLIENT_ID"])


class ListReposTests(unittest.TestCase):
    def test_filters_by_push_owner_and_archived(self):
        page = [{"full_name": "Acme/api", "permissions": {"push": True}},
                {"full_name": "acme/old", "archived": True, "permissions": {"push": True}},
                {"full_name": "acme/ro", "permissions": {"push": False}},
                {"full_name": "other/app", "permissions": {"push": True, "admin": True}}]
        fake = Fake()
        fake.call = lambda path, method="GET", body=None: page if path.endswith("page=1&sort=pushed") else []
        self.assertEqual([r["repo"] for r in installer.list_repos(fake)], ["Acme/api", "other/app"])
        self.assertEqual([r["repo"] for r in installer.list_repos(fake, ["acme"])], ["Acme/api"])


class SettingsTests(unittest.TestCase):
    def test_install_block(self):
        parsed = installer.load_install_settings({"owners": ["RLM-IT", "ramirleite1987-bot"],
                                                  "app": {"client_id": "Iv23abc"},
                                                  "action": {"sha": SHA, "version": "0.9.0"}})
        self.assertEqual(parsed["owners"], ["ramirleite1987-bot", "rlm-it"])
        self.assertEqual(parsed["app"], {"slug": "codemurphy", "client_id": "Iv23abc"})
        for bad in ({"owners": "acme"}, {"app": {"slug": "Bad Slug"}}, {"action": {"sha": "main", "version": "1"}},
                    {"other": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                installer.load_install_settings(bad)


class PanelInstallTests(unittest.TestCase):
    def make(self, fake, install=None, secrets=None):
        settings = panel.load_settings({"repos": ["acme/web"], "install": install or {"owners": ["acme"]}})
        return panel.Panel(settings, github=fake, posthog_token="", install_secrets=secrets or {})

    def test_options_never_expose_secret_values(self):
        p = self.make(Fake(), install={"app": {"client_id": "Iv23abc"}},
                      secrets={"CODEMURPHY_APP_PRIVATE_KEY": "PEM-SECRET"})
        data = p.get("/api/install/options", {})
        self.assertEqual(data["panel_has"], {"app_private_key": True, "app_client_id": True,
                                             "posthog_project_key": False})
        self.assertNotIn("PEM-SECRET", json.dumps(data))
        # The wizard starts from the first one: a plan that anyone can still buy.
        self.assertEqual(next(iter(data["presets"])), "opencode-go")

    def test_owner_allowlist_and_models_tab_access(self):
        p = self.make(Fake())
        with self.assertRaises(panel.PanelError):
            p.post("/api/install/preview", {"options": {"repo": "evil/repo", "primary": {"preset": "openai-mini"}}})
        self.assertEqual(p.repo(REPO), REPO)  # installed repos of allowed owners open in the Models tab
        with self.assertRaises(panel.PanelError):
            p.repo("evil/repo")

    def test_preview_and_install(self):
        fake = Fake()
        p = self.make(fake)
        body = {"options": {"repo": REPO, "primary": {"preset": "openai-mini"}}}
        preview = p.post("/api/install/preview", body)
        self.assertEqual(preview["release"], RELEASE)
        self.assertIn(f"@{SHA} # v0.9.0", preview["workflow"])
        self.assertEqual(fake.writes(), [])
        result = p.post("/api/install", body)
        self.assertEqual(result["url"], f"https://github.com/{REPO}/pull/12")

    def test_inspect_reports_a_missing_release_without_failing(self):
        p = self.make(Fake(tags=[]))
        data = p.get("/api/install/inspect", {"repo": [REPO]})
        self.assertIsNone(data["release"])
        self.assertIn("v" + __version__, data["release_error"])

    def test_invalid_options_are_a_bad_request(self):
        p = self.make(Fake())
        with self.assertRaises(panel.PanelError) as caught:
            p.post("/api/install", {"options": {"repo": REPO, "primary": {"preset": "nope"}}})
        self.assertEqual(caught.exception.status, HTTPStatus.BAD_REQUEST)

    def test_ingest_host_follows_the_posthog_region(self):
        self.assertEqual(panel._ingest_host({"host": "https://eu.posthog.com"}), "https://eu.i.posthog.com")
        self.assertEqual(panel._ingest_host(None), "https://us.i.posthog.com")


if __name__ == "__main__":
    unittest.main()
