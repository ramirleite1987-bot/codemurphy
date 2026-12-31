"""Install CodeMurphy on a repository from the panel: one pull request plus the Actions secrets it needs.

The wizard in the panel sends the options chosen by the operator. This module turns them into
`.github/workflows/codemurphy.yml` (every `uses:` pinned to a full commit SHA with a `# vX.Y.Z` comment) and
`.codemurphy.json`, validates the config with the Action's own rules, and opens one pull request on the target
repository. Nothing runs until that pull request is merged.

Secrets are optional and stored through the GitHub API: values typed in the wizard, or kept by the panel itself
(the GitHub App private key, the PostHog project key), are encrypted on the server with the repository's public key
(libsodium sealed box) and never written to disk, logs or the page.
"""
import base64
from datetime import datetime, timezone
from http import HTTPStatus
import json
import re
from urllib.parse import quote, urlsplit

from .config import REPO, RUNNERS, SEVERITIES, WORKFLOW_REVIEW_MODES, repo_name
from .sealedbox import seal

ACTION_REPO = "ramirleite1987-bot/codemurphy"
# The settings action (workflow.runner/review/publish/review_mode) the generated workflow relies on.
MIN_RELEASE = (0, 8, 0)
APP_TOKEN_ACTION = "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0"
UPLOAD_ACTION = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2"
WORKFLOW_PATH = ".github/workflows/codemurphy.yml"
CONFIG_PATH = ".codemurphy.json"
INSTALL_BRANCH_PREFIX = "codemurphy-panel/install-"
APP_SECRET, APP_VARIABLE = "CODEMURPHY_APP_PRIVATE_KEY", "CODEMURPHY_APP_CLIENT_ID"
POSTHOG_SECRET = "POSTHOG_PROJECT_KEY"
VERSION_TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)\Z")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,33}\Z")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,179}\Z")
OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z")
MAX_SECRET = 16_000

# provider -> (secret / variable the model reads, Action input that exposes it)
PROVIDERS = {
    "openai-compatible": ("OPENAI_API_KEY", "openai-api-key"),
    "anthropic": ("ANTHROPIC_API_KEY", "anthropic-api-key"),
    "openrouter": ("OPENROUTER_API_KEY", "openrouter-api-key"),
    "cline": ("CLINE_API_KEY", "cline-api-key"),
    "opencode-go": ("OPENCODE_API_KEY", "opencode-api-key"),
}
# First release whose Action knows the provider; an older pin would reject the config and stop every review.
PROVIDER_SINCE = {"opencode-go": (0, 12, 0)}
# Settings for any model of the provider: most OpenCode Go models reason before answering, which takes tokens and time.
PROVIDER_DEFAULTS = {"opencode-go": {"entry": {"max_output_tokens": 32000}, "review": {"timeout": 300}}}
# Starting points the wizard offers, the default first. Each is a model entry (without id) plus review settings it needs.
PRESETS = {
    # The wizard replaces the model with one picked from the live list (catalog.py).
    "opencode-go": {
        "label": "OpenCode Go · modelo da assinatura", "provider": "opencode-go", "model": "glm-5.3",
        **PROVIDER_DEFAULTS["opencode-go"]},
    "openai-mini": {
        "label": "OpenAI · gpt-5-mini", "provider": "openai-compatible", "model": "gpt-5-mini",
        "entry": {"reasoning_effort": "low", "max_output_tokens": 6000}, "review": {}},
    "anthropic-sonnet": {
        "label": "Anthropic · Claude Sonnet 4.6", "provider": "anthropic", "model": "claude-sonnet-4-6",
        "entry": {"max_output_tokens": 4000}, "review": {}},
    "openrouter-gpt": {
        "label": "OpenRouter · GPT-5.4 mini", "provider": "openrouter", "model": "openai/gpt-5.4-mini",
        "entry": {"token_parameter": "max_completion_tokens", "json_schema": True, "max_output_tokens": 5000},
        "review": {}},
    "openrouter-claude": {
        "label": "OpenRouter · Claude Sonnet 4.6", "provider": "openrouter", "model": "anthropic/claude-sonnet-4.6",
        "entry": {"token_parameter": "max_tokens", "json_schema": True, "max_output_tokens": 4000}, "review": {}},
    # No longer sold or renewed since 2026-12-16 (https://docs.cline.bot/joining-replit).
    "cline-deepseek": {
        "label": "Cline Pass · DeepSeek v4.1 Flash (acaba em 15/01/2027)",
        "provider": "cline", "model": "cline-pass/deepseek-v4.1-flash",
        "entry": {"json_schema": True, "max_output_tokens": 64000, "reasoning_effort": "minimal"},
        "review": {"chunk_chars": 3000, "timeout": 300}},
}


class InstallError(ValueError):
    def __init__(self, message, status=HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


# --- Options ------------------------------------------------------------------------------------

def _bool(value, label, default=False):
    if value is None:
        return default
    if type(value) is not bool:
        raise InstallError(f"{label} must be true or false")
    return value


def _model(raw, label):
    """A wizard model choice: {"preset": name} or {"provider", "model"}, optionally both (preset with another name)."""
    if not isinstance(raw, dict) or raw.keys() - {"preset", "provider", "model"}:
        raise InstallError(f"{label}: choose a preset or a provider and model")
    preset = raw.get("preset")
    if preset is not None and preset not in PRESETS:
        raise InstallError(f"{label}: unknown preset")
    base = PRESETS.get(preset, {})
    provider = raw.get("provider") or base.get("provider")
    if provider not in PROVIDERS:
        raise InstallError(f"{label}: provider must be one of " + ", ".join(PROVIDERS))
    if base and provider != base["provider"]:
        base = {}  # another provider: the preset's tuning does not apply
    base = base or PROVIDER_DEFAULTS.get(provider, {})
    model = raw.get("model") or base.get("model")
    if not isinstance(model, str) or not MODEL_NAME.fullmatch(model):
        raise InstallError(f"{label}: invalid model name")
    entry = {"provider": provider, "model": model, "api_key_env": PROVIDERS[provider][0], **base.get("entry", {})}
    if provider == "anthropic":
        entry.pop("reasoning_effort", None)
    return entry, dict(base.get("review", {}))


def normalize(options):
    """Checks the wizard options and fills the defaults. Raises InstallError with a message for the page."""
    if not isinstance(options, dict):
        raise InstallError("options must be an object")
    allowed = {"repo", "primary", "verifier", "runner", "review", "publish", "review_mode", "approval",
               "min_severity", "language", "telemetry", "secrets", "copy_app", "replace_workflow", "replace_config"}
    unknown = options.keys() - allowed
    if unknown:
        raise InstallError("Unknown options: " + ", ".join(sorted(unknown)))
    repo = options.get("repo")
    if not repo_name(repo):
        raise InstallError("Choose a repository (owner/name)")
    primary, review_extra = _model(options.get("primary"), "Primary model")
    verifier = None
    if options.get("verifier"):
        verifier, extra = _model(options["verifier"], "Verifier")
        review_extra = {**extra, **review_extra}
    runner = options.get("runner") or "github"
    if runner not in RUNNERS:
        raise InstallError("runner must be one of " + ", ".join(RUNNERS))
    mode = options.get("review_mode") or "comment"
    if mode not in WORKFLOW_REVIEW_MODES:
        raise InstallError("review_mode must be comment or approve-reject")
    severity = options.get("min_severity") or "medium"
    if severity not in SEVERITIES:
        raise InstallError("min_severity must be one of " + ", ".join(SEVERITIES))
    language = options.get("language", "Português do Brasil")
    if language is not None and (not isinstance(language, str) or len(language) > 80 or "\x00" in language):
        raise InstallError("language must be a short text")
    approval = options.get("approval")
    if approval is not None:
        if not isinstance(approval, dict) or approval.keys() - {"min_score"}:
            raise InstallError("approval accepts min_score only (the panel's Models tab edits the rest)")
        score = approval.get("min_score", 80)
        if type(score) is not int or not 0 <= score <= 100:
            raise InstallError("approval.min_score must be an integer from 0 to 100")
        approval = {"min_score": score}
    telemetry = options.get("telemetry") or {}
    if not isinstance(telemetry, dict) or telemetry.keys() - {"enabled", "host"}:
        raise InstallError("telemetry needs enabled and host")
    host = telemetry.get("host") or "https://us.i.posthog.com"
    parts = urlsplit(host) if isinstance(host, str) else None
    if (not parts or parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.path not in ("", "/") or "'" in host):
        raise InstallError("telemetry.host must be an https origin")
    secrets = options.get("secrets") or {}
    if not isinstance(secrets, dict):
        raise InstallError("secrets must be an object")
    allowed_secrets = {PROVIDERS[m["provider"]][0] for m in (primary, verifier) if m} | {POSTHOG_SECRET}
    clean = {}
    for name, value in secrets.items():
        if value in (None, ""):
            continue
        if name not in allowed_secrets:
            raise InstallError(f"The wizard does not store the secret {name}")
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_SECRET or "\x00" in value:
            raise InstallError(f"Invalid value for {name}")
        clean[name] = value.strip()
    return {
        "repo": repo, "primary": primary, "verifier": verifier, "review_extra": review_extra, "runner": runner,
        "review": _bool(options.get("review"), "review", True), "publish": _bool(options.get("publish"), "publish"),
        "review_mode": mode, "approval": approval, "min_severity": severity, "language": language or None,
        "telemetry": {"enabled": _bool(telemetry.get("enabled"), "telemetry.enabled"), "host": host.rstrip("/")},
        "secrets": clean, "copy_app": _bool(options.get("copy_app"), "copy_app", True),
        "replace_workflow": _bool(options.get("replace_workflow"), "replace_workflow"),
        "replace_config": _bool(options.get("replace_config"), "replace_config"),
    }


# --- Files --------------------------------------------------------------------------------------

def build_config(opts):
    """The .codemurphy.json the wizard proposes."""
    primary = {"id": "reviewer", **opts["primary"]}
    models = [primary]
    review = {"min_severity": opts["min_severity"], "structured_comments": True, **opts["review_extra"]}
    if opts["language"]:
        review["language"] = opts["language"]
    if opts["verifier"]:
        models.append({"id": "verifier", **opts["verifier"]})
        review["verify_with"] = "verifier"
    if opts["approval"]:
        review["approval"] = dict(opts["approval"])
        if not opts["verifier"]:
            review["approval"]["require_verifier"] = False
    workflow = {"runner": opts["runner"]}
    if not opts["review"]:
        workflow["review"] = False
    if opts["publish"]:
        workflow["publish"] = True
    if opts["review_mode"] != "comment":
        workflow["review_mode"] = opts["review_mode"]
    return {"primary": "reviewer", "models": models, "review": review, "workflow": workflow}


def _yaml_string(value):
    # Branch names may hold characters YAML would read as syntax; single quotes keep them literal.
    return "'" + value.replace("'", "''") + "'"


# Where the "Review settings" job runs: it decides where the other jobs run, so it cannot read that from the config.
# A self-hosted choice keeps it off GitHub-hosted minutes too.
SETTINGS_RUNNERS = {"github": "ubuntu-latest", "vps": "[self-hosted, linux, x64, vps]",
                    "vps-review": "[self-hosted, linux, x64, vps]"}


def _trigger(public):
    """pull_request_target, except in public repositories, where GitHub blocks it by default since 2026-12-02."""
    if public:
        return ("# Public repository: GitHub blocks pull_request_target here by default (since 2026-12-02), so the\n"
                "# review runs on pull_request. Fork PRs are skipped below; they would bring their own workflow.\n"
                "on:\n  pull_request:\n")
    return "on:\n  pull_request_target:\n"


def render_workflow(opts, release, branch, app_slug="codemurphy", public=False):
    """The caller workflow, in the shape of examples/github-review-settings.yml, for one repository."""
    if not SHA_RE.fullmatch(release["sha"]) or not VERSION_TAG.fullmatch("v" + release["version"]):
        raise InstallError("Invalid CodeMurphy release")
    if not SLUG.fullmatch(app_slug):
        raise InstallError("Invalid GitHub App slug")
    pin = f"{release['sha']} # v{release['version']}"
    base = _yaml_string(branch)
    envs = []
    for model in (opts["primary"], opts["verifier"]):
        if model:
            env, field = PROVIDERS[model["provider"]]
            if (env, field) not in envs:
                envs.append((env, field))
    keys = "".join(f"          {field}: ${{{{ secrets.{env} }}}}\n" for env, field in envs)
    telemetry = ""
    if opts["telemetry"]["enabled"]:
        telemetry = (f"          posthog-api-key: ${{{{ secrets.{POSTHOG_SECRET} }}}}\n"
                     f"          posthog-host: {_yaml_string(opts['telemetry']['host'])}\n")
    return f"""# CodeMurphy review, installed from the CodeMurphy panel.
# Runner, model review, publication and review mode come from .codemurphy.json on {branch}
# (workflow.runner, workflow.review, workflow.publish, workflow.review_mode); the panel changes them by pull request.
# Provider keys stay repository secrets: without them the review step warns and finishes green.
# With the {APP_VARIABLE} variable and {APP_SECRET} secret, reviews are posted as {app_slug}[bot].
# Every CodeMurphy uses: is pinned to the same full SHA; update them together.
name: CodeMurphy review
{_trigger(public)}    branches: [{base}]
    types: [opened, synchronize, reopened, ready_for_review]
concurrency:
  group: codemurphy-${{{{ github.event.pull_request.number }}}}
  cancel-in-progress: true
permissions:
  contents: read
  # Only used to post comment reviews as github-actions[bot] when the App is not configured.
  pull-requests: write
jobs:
  settings:
    name: Review settings
    if: >-
      !github.event.pull_request.draft &&
      github.event.pull_request.head.repo.full_name == github.repository
    runs-on: {SETTINGS_RUNNERS[opts["runner"]]}
    timeout-minutes: 2
    outputs:
      runs-on: ${{{{ steps.read.outputs.runs-on }}}}
      review: ${{{{ steps.read.outputs.review }}}}
      publish: ${{{{ steps.read.outputs.publish }}}}
      review-mode: ${{{{ steps.read.outputs.review-mode }}}}
    steps:
      - id: read
        uses: {ACTION_REPO}/settings@{pin}
        with:
          trusted-base: {base}

  static:
    name: Credential check
    needs: settings
    runs-on: ${{{{ fromJSON(needs.settings.outputs.runs-on) }}}}
    timeout-minutes: 5
    steps:
      - uses: {ACTION_REPO}@{pin}
        with:
          trusted-base: {base}
          static-only: 'true'
          publish: 'false'

  review:
    name: Model review
    needs: settings
    if: needs.settings.outputs.review == 'true' && github.actor != 'dependabot[bot]'
    runs-on: ${{{{ fromJSON(needs.settings.outputs.runs-on) }}}}
    timeout-minutes: 15
    steps:
      - id: app
        if: vars.{APP_VARIABLE} != ''
        uses: {APP_TOKEN_ACTION}
        with:
          client-id: ${{{{ vars.{APP_VARIABLE} }}}}
          private-key: ${{{{ secrets.{APP_SECRET} }}}}
          permission-contents: read
          permission-pull-requests: write
      - name: Verify CodeMurphy identity
        if: vars.{APP_VARIABLE} != '' && (steps.app.outputs.app-slug != '{app_slug}' || steps.app.outputs.token == '')
        run: |
          echo "::error::Expected an installation token for {app_slug}[bot]."
          exit 1
      - id: review
        uses: {ACTION_REPO}@{pin}
        with:
          github-token: ${{{{ steps.app.outputs.token || github.token }}}}
          publisher-login: ${{{{ steps.app.outputs.token != '' && format('{{0}}[bot]', steps.app.outputs.app-slug) || '' }}}}
          trusted-base: {base}
{keys}          mode: primary
          publish: ${{{{ needs.settings.outputs.publish }}}}
          review-mode: ${{{{ needs.settings.outputs.review-mode }}}}
          publish-scope: primary
{telemetry}      - if: ${{{{ !cancelled() && steps.review.outputs.report-path != '' }}}}
        uses: {UPLOAD_ACTION}
        with:
          name: codemurphy-pr-${{{{ github.event.pull_request.number }}}}-${{{{ github.run_attempt }}}}
          path: ${{{{ steps.review.outputs.report-path }}}}
          retention-days: 7
          if-no-files-found: ignore
"""


SHA_RE = re.compile(r"[a-f0-9]{40}\Z")


# --- GitHub -------------------------------------------------------------------------------------

def _version(name):
    match = VERSION_TAG.fullmatch(name or "")
    return tuple(int(x) for x in match.groups()) if match else None


def resolve_release(github, preferred, pinned=None):
    """The CodeMurphy release to pin: settings' pin, else the tag of the panel's own version, else the newest tag
    that has the settings action."""
    if pinned:
        return dict(pinned)
    tags = github.call(f"/repos/{ACTION_REPO}/tags?per_page=100")
    versions = {}
    for tag in tags:
        version = _version(tag.get("name"))
        sha = (tag.get("commit") or {}).get("sha", "")
        if version and version >= MIN_RELEASE and SHA_RE.fullmatch(sha):
            versions[version] = sha
    wanted = _version("v" + preferred)
    if wanted in versions:
        chosen = wanted
    elif versions:
        chosen = max(versions)
    else:
        raise InstallError(f"No CodeMurphy release with the settings action (v0.8.0 or newer) is tagged yet. "
                           f"Create the tag v{preferred} on {ACTION_REPO}, or set install.action in the panel "
                           "settings.", HTTPStatus.CONFLICT)
    return {"sha": versions[chosen], "version": ".".join(map(str, chosen))}


def require_release(release, providers):
    """Refuses a release whose Action does not know one of the providers."""
    for provider in providers:
        since = PROVIDER_SINCE.get(provider, MIN_RELEASE)
        if _version("v" + release["version"]) < since:
            raise InstallError(f"{provider} needs CodeMurphy v{'.'.join(map(str, since))} or newer and the release "
                               f"to pin is v{release['version']}", HTTPStatus.CONFLICT)
    return release


_USES = re.compile(r"^(?P<head>[ \t]*(?:-[ \t]+)?uses:[ \t]*)(?P<action>" + re.escape(ACTION_REPO) +
                   r"(?:/[\w./-]+)?)@[^\s#]+(?:[ \t]*#[ \t]*v(?P<version>\d+\.\d+\.\d+))?[^\n]*$", re.M)
_KEY_INPUTS = {field for _, field in PROVIDERS.values()} | {"compatible-api-key"}


def upgrade_workflow(text, providers, release):
    """An existing caller workflow changed so its review step can use `providers`: each key is passed next to the keys
    already there, and pins older than the first release that knows the provider move to `release`.
    Returns the same text when nothing is missing."""
    lines, run, added = text.split("\n"), None, 0
    needed = [(PROVIDERS[p][1], PROVIDERS[p][0]) for p in dict.fromkeys(providers)]
    result = []

    def close():
        nonlocal added
        if run:
            for field, env in needed:
                if field not in run["fields"]:
                    result.append(f"{run['indent']}{field}: ${{{{ secrets.{env} }}}}{run['end']}")
                added += 1
    for line in lines:
        match = re.match(r"([ \t]*)([a-z-]+):", line)
        if match and match[2] in _KEY_INPUTS:
            if not run:
                run = {"indent": match[1], "fields": set(), "end": "\r" if line.endswith("\r") else ""}
            run["fields"].add(match[2])
        else:
            close()
            run = None
        result.append(line)
    close()
    if needed and not added:
        raise InstallError(f"{WORKFLOW_PATH} passes no provider key to CodeMurphy, so I cannot tell where to add "
                           f"{needed[0][0]}. Reinstall it from the Install tab or edit it by hand", HTTPStatus.CONFLICT)
    text = "\n".join(result)
    since = max((PROVIDER_SINCE.get(p, MIN_RELEASE) for p in providers), default=MIN_RELEASE)
    if any(_version("v" + (m["version"] or "0.0.0")) < since for m in _USES.finditer(text)):
        # Every CodeMurphy action moves together, as the generated workflow asks.
        require_release(release, providers)
        text = _USES.sub(lambda m: f"{m['head']}{m['action']}@{release['sha']} # v{release['version']}"
                         + ("\r" if m[0].endswith("\r") else ""), text)
    return text


def list_repos(github, owners=()):
    """Repositories the panel token can push to, newest activity first (at most 300)."""
    found = []
    for page in (1, 2, 3):
        batch = github.call(f"/user/repos?per_page=100&page={page}&sort=pushed")
        for repo in batch:
            name = repo.get("full_name", "")
            if (not REPO.fullmatch(name) or repo.get("archived") or repo.get("disabled")
                    or not (repo.get("permissions") or {}).get("push")):
                continue
            if owners and name.split("/")[0].lower() not in owners:
                continue
            found.append({"repo": name, "private": bool(repo.get("private")),
                          "default_branch": repo.get("default_branch"), "pushed_at": repo.get("pushed_at"),
                          "admin": bool((repo.get("permissions") or {}).get("admin"))})
        if len(batch) < 100:
            break
    return found


def _exists(github, path, not_found):
    try:
        return github.call(path)
    except Exception as exc:  # the panel's PanelError, without importing the panel
        if getattr(exc, "status", None) == HTTPStatus.NOT_FOUND:
            return not_found
        raise


def _known(github, path):
    """True/False when GitHub answers, None when the token cannot read it."""
    try:
        github.call(path)
        return True
    except Exception as exc:
        if getattr(exc, "status", None) == HTTPStatus.NOT_FOUND:
            return False
        if getattr(exc, "status", None) is not None:
            return None
        raise


def inspect(github, repo):
    meta = github.call(f"/repos/{repo}")
    branch = meta["default_branch"]
    ref = quote(branch)
    workflow = _exists(github, f"/repos/{repo}/contents/{WORKFLOW_PATH}?ref={ref}", None)
    config = _exists(github, f"/repos/{repo}/contents/{CONFIG_PATH}?ref={ref}", None)
    names = sorted({env for env, _ in PROVIDERS.values()} | {POSTHOG_SECRET, APP_SECRET})
    return {
        "repo": repo, "branch": branch, "private": bool(meta.get("private")),
        "admin": bool((meta.get("permissions") or {}).get("admin")),
        "workflow_exists": workflow is not None, "config_exists": config is not None,
        "secrets": {name: _known(github, f"/repos/{repo}/actions/secrets/{name}") for name in names},
        "variables": {APP_VARIABLE: _known(github, f"/repos/{repo}/actions/variables/{APP_VARIABLE}")},
    }


def _put_file(github, repo, path, content, branch, message, sha=None):
    body = {"message": message, "branch": branch,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii")}
    if sha:
        body["sha"] = sha
    github.call(f"/repos/{repo}/contents/{quote(path)}", "PUT", body)


def store_secrets(github, repo, values):
    """Seals each value with the repository's public key and stores it. Returns one step per secret."""
    if not values:
        return []
    key = github.call(f"/repos/{repo}/actions/secrets/public-key")
    public = base64.b64decode(key["key"])
    steps = []
    for name, value in values.items():
        sealed = base64.b64encode(seal(value, public)).decode("ascii")
        try:
            github.call(f"/repos/{repo}/actions/secrets/{name}", "PUT",
                        {"encrypted_value": sealed, "key_id": key["key_id"]})
            steps.append({"name": name, "kind": "secret", "ok": True})
        except Exception as exc:
            steps.append({"name": name, "kind": "secret", "ok": False, "error": _short(exc)})
    return steps


def store_variable(github, repo, name, value):
    try:
        current = _exists(github, f"/repos/{repo}/actions/variables/{name}", None)
        if current is None:
            github.call(f"/repos/{repo}/actions/variables", "POST", {"name": name, "value": value})
        elif current.get("value") != value:
            github.call(f"/repos/{repo}/actions/variables/{name}", "PATCH", {"name": name, "value": value})
        return {"name": name, "kind": "variable", "ok": True}
    except Exception as exc:
        return {"name": name, "kind": "variable", "ok": False, "error": _short(exc)}


def _short(exc):
    return " ".join(str(exc).split())[:200]


def _pr_body(opts, release, kept_config, app_slug):
    keys = sorted({PROVIDERS[m["provider"]][0] for m in (opts["primary"], opts["verifier"]) if m})
    if opts["telemetry"]["enabled"]:
        keys.append(POSTHOG_SECRET)
    lines = [
        "Instala o CodeMurphy neste repositório (aberto pelo painel do CodeMurphy).", "",
        f"- `{WORKFLOW_PATH}`: revisão das PRs para a branch base, Action fixada em "
        f"`{release['sha'][:7]}` (v{release['version']}).",
        f"- `{CONFIG_PATH}`: " + ("mantido como está na branch base." if kept_config else
                                  "modelos, publicação e regras de aprovação escolhidos no assistente."),
        "", "Antes do merge, confira em **Settings → Secrets and variables → Actions**:", "",
    ]
    lines += [f"- [ ] segredo `{name}`" for name in keys]
    lines += [f"- [ ] para publicar como `{app_slug}[bot]`: segredo `{APP_SECRET}`, variável `{APP_VARIABLE}` e o "
              f"[GitHub App instalado](https://github.com/apps/{app_slug}/installations/new) neste repositório", "",
              "O workflow só lê a configuração da branch base, então tudo passa a valer depois do merge."]
    return "\n".join(lines)


def install(github, opts, release, *, app=None, panel_secrets=None, now=None):
    """Opens the installation pull request, then stores the chosen secrets. Returns the PR and every step's result.

    `app` is {"slug", "client_id"} from the panel settings; `panel_secrets` maps secret names to values the panel
    holds (App private key, PostHog project key), copied only when the operator asked for them.
    """
    repo = opts["repo"]
    app = app or {}
    slug = app.get("slug") or "codemurphy"
    meta = github.call(f"/repos/{repo}")
    if not (meta.get("permissions") or {}).get("push", True):
        raise InstallError("The panel token cannot push to this repository", HTTPStatus.FORBIDDEN)
    branch = meta["default_branch"]
    ref = quote(branch)
    workflow = _exists(github, f"/repos/{repo}/contents/{WORKFLOW_PATH}?ref={ref}", None)
    if workflow is not None and not opts["replace_workflow"]:
        raise InstallError(f"{WORKFLOW_PATH} already exists on {branch}. Tick “replace the workflow” to update it, "
                           "or use the Models tab.", HTTPStatus.CONFLICT)
    config = _exists(github, f"/repos/{repo}/contents/{CONFIG_PATH}?ref={ref}", None)
    keep_config = config is not None and not opts["replace_config"]
    workflow_text = render_workflow(opts, release, branch, slug, public=not meta.get("private", True))
    config_text = json.dumps(build_config(opts), indent=2, ensure_ascii=False) + "\n"

    head = github.call(f"/repos/{repo}/git/ref/heads/{ref}")["object"]["sha"]
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    work = f"{INSTALL_BRANCH_PREFIX}{stamp}"
    github.call(f"/repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{work}", "sha": head})
    _put_file(github, repo, WORKFLOW_PATH, workflow_text, work, "ci: add CodeMurphy review",
              (workflow or {}).get("sha"))
    if not keep_config:
        _put_file(github, repo, CONFIG_PATH, config_text, work, "chore(codemurphy): add review settings",
                  (config or {}).get("sha"))
    pull = github.call(f"/repos/{repo}/pulls", "POST", {
        "title": "ci: install CodeMurphy review", "head": work, "base": branch,
        "body": _pr_body(opts, release, keep_config, slug)})

    values = dict(opts["secrets"])
    panel_secrets = panel_secrets or {}
    if opts["telemetry"]["enabled"] and POSTHOG_SECRET not in values and panel_secrets.get(POSTHOG_SECRET):
        values[POSTHOG_SECRET] = panel_secrets[POSTHOG_SECRET]
    steps = []
    if opts["copy_app"] and panel_secrets.get(APP_SECRET):
        values[APP_SECRET] = panel_secrets[APP_SECRET]
    try:
        steps += store_secrets(github, repo, values)
    except Exception as exc:  # no access to the public key: report every secret as not stored
        steps += [{"name": n, "kind": "secret", "ok": False, "error": _short(exc)} for n in values]
    if opts["copy_app"] and app.get("client_id"):
        steps.append(store_variable(github, repo, APP_VARIABLE, app["client_id"]))
    return {"number": pull["number"], "url": pull["html_url"], "branch": work, "release": release,
            "kept_config": keep_config, "steps": steps,
            "app_install_url": f"https://github.com/apps/{slug}/installations/new"}


def load_install_settings(raw):
    """The optional "install" block of the panel settings."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or raw.keys() - {"owners", "app", "action"}:
        raise ValueError("install accepts owners, app and action")
    owners = raw.get("owners", [])
    if not isinstance(owners, list) or not all(isinstance(o, str) and OWNER.fullmatch(o) for o in owners):
        raise ValueError("install.owners must list GitHub users or organizations")
    app = raw.get("app")
    if app is not None:
        if not isinstance(app, dict) or app.keys() - {"slug", "client_id"}:
            raise ValueError("install.app needs slug and client_id")
        if not SLUG.fullmatch(app.get("slug", "codemurphy")):
            raise ValueError("install.app.slug must be the App's URL name")
        client = app.get("client_id")
        if client is not None and (not isinstance(client, str) or not re.fullmatch(r"[A-Za-z0-9.]{4,64}", client)):
            raise ValueError("install.app.client_id must be the App's Client ID")
        app = {"slug": app.get("slug", "codemurphy"), "client_id": client}
    action = raw.get("action")
    if action is not None:
        if (not isinstance(action, dict) or action.keys() != {"sha", "version"}
                or not isinstance(action["sha"], str) or not SHA_RE.fullmatch(action["sha"])
                or not isinstance(action["version"], str) or not VERSION_TAG.fullmatch("v" + action["version"])):
            raise ValueError('install.action must be {"sha": "<40 hex>", "version": "X.Y.Z"}')
        action = dict(action)
    return {"owners": sorted({o.lower() for o in owners}), "app": app, "action": action}
