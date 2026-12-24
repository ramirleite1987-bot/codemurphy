"""Private web panel: run history, errors and metrics, ad hoc evaluations, and settings changed by pull request.

`codemurphy panel --config panel.json` serves a small page on the loopback address. It is made
to sit behind a private network (for example `tailscale serve`), never on the public internet.

* Metrics come from PostHog (HogQL queries with a personal API key), read on the server.
* Run history and errors come from GitHub Actions (runs.py); an evaluation asks a model chosen by the operator to
  judge the findings CodeMurphy reported on one PR (evaluator.py).
* The model settings of each allowed repository are read from its default branch. A change is
  validated with the same rules the GitHub Action applies to a base-branch config and then
  proposed as a pull request on `.codemurphy.json`; it only takes effect once it is merged.
* Credentials are read from systemd credentials or the environment and never reach the page.
"""
import base64
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, quote, urlsplit

from . import __version__, catalog, evaluator, installer, runs
from .config import BASE_CONFIG_KEY_ENVS, REPO, RUNNERS, ConfigError, load_config, repo_name, safe_path
from .http import RequestError, json_request
from .panel_api import GitHubClient, PanelError
from .redact import redact

WEB_DIR = Path(__file__).with_name("panel_web")
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/assistants.js": ("assistants.js", "text/javascript; charset=utf-8"),
          "/activity.js": ("activity.js", "text/javascript; charset=utf-8"),
          "/logo.svg": ("logo.svg", "image/svg+xml"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}
CSRF_HEADER = "X-CodeMurphy-Panel"
BRANCH_PREFIX = "codemurphy-panel/"
MAX_BODY = 200_000


# --- Settings -----------------------------------------------------------------------------------

def _secret(name, env):
    """systemd LoadCredential first, then the environment."""
    folder = os.getenv("CREDENTIALS_DIRECTORY")
    if folder:
        path = Path(folder) / name
        if path.is_file():
            return path.read_text(encoding="utf-8").strip() or None
    return (os.getenv(env) or "").strip() or None


def load_settings(raw):
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise ConfigError("Panel settings must be a JSON object")
    unknown = data.keys() - {"listen", "port", "allowed_hosts", "repos", "config_path", "config_paths", "posthog",
                             "dashboard_url", "install"}
    if unknown:
        raise ConfigError(f"Unknown panel settings: {', '.join(sorted(unknown))}")
    repos = data.get("repos", [])
    if (not isinstance(repos, list) or not repos or len(repos) > 50 or
            not all(repo_name(r) for r in repos) or len(set(repos)) != len(repos)):
        raise ConfigError("repos must list 1 to 50 distinct owner/name repositories")
    config_path = data.get("config_path", ".codemurphy.json")
    if not safe_path(config_path):
        raise ConfigError("config_path must be a safe repository-relative path")
    # A repository whose model review reads another file (for example .codemurphy.openrouter.json, kept apart
    # so the credential check keeps its own scope) names it here.
    config_paths = data.get("config_paths", {})
    if (not isinstance(config_paths, dict) or not set(config_paths) <= set(repos)
            or not all(isinstance(v, str) and safe_path(v) for v in config_paths.values())):
        raise ConfigError("config_paths must map listed repositories to safe repository-relative paths")
    port = data.get("port", 8787)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ConfigError("port must be an integer from 1 to 65535")
    listen = data.get("listen", "127.0.0.1")
    try:
        if not ipaddress.ip_address(listen).is_loopback:
            raise ConfigError("The panel listens on a loopback address only; publish it with tailscale serve")
    except ValueError:
        raise ConfigError("listen must be an IP address") from None
    hosts = data.get("allowed_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) and re.fullmatch(r"[A-Za-z0-9.-]{1,253}", h)
                                              for h in hosts):
        raise ConfigError("allowed_hosts must list host names")
    posthog = data.get("posthog")
    if posthog is not None:
        if not isinstance(posthog, dict) or posthog.keys() - {"host", "project_id"}:
            raise ConfigError("posthog needs host and project_id")
        host = posthog.get("host", "https://us.posthog.com")
        parts = urlsplit(host) if isinstance(host, str) else None
        if (not parts or parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or parts.path not in ("", "/")):
            raise ConfigError("posthog.host must be an https origin")
        if type(posthog.get("project_id")) is not int or posthog["project_id"] <= 0:
            raise ConfigError("posthog.project_id must be the numeric project ID")
        posthog = {"host": host.rstrip("/"), "project_id": posthog["project_id"]}
    dashboard = data.get("dashboard_url")
    if dashboard is not None and (not isinstance(dashboard, str) or urlsplit(dashboard).scheme != "https"):
        raise ConfigError("dashboard_url must be an https URL")
    try:
        install = installer.load_install_settings(data.get("install"))
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    return {"listen": listen, "port": port, "allowed_hosts": hosts, "repos": repos,
            "config_path": config_path, "config_paths": dict(config_paths), "posthog": posthog,
            "dashboard_url": dashboard, "install": install}


# --- Model settings -----------------------------------------------------------------------------

def validate_config(value):
    """The rules of a base-branch config in the Action, plus a stable JSON rendering."""
    if not isinstance(value, dict):
        raise PanelError("The configuration must be a JSON object")
    try:
        config = load_config(value)
    except ConfigError as exc:
        raise PanelError(str(exc)) from None
    if not config.models:
        raise PanelError("Configure at least one model")
    if any(m.api_key_env not in BASE_CONFIG_KEY_ENVS for m in config.models):
        raise PanelError("Each model must use a credential variable the Action exposes: " +
                         ", ".join(sorted(k for k in BASE_CONFIG_KEY_ENVS if k)))
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _contents_path(repo, path):
    return f"/repos/{repo}/contents/{quote(path)}"


def read_repo(github, repo, path):
    meta = github.call(f"/repos/{repo}")
    branch = meta["default_branch"]
    try:
        doc = github.call(f"{_contents_path(repo, path)}?ref={quote(branch)}")
    except PanelError as exc:
        if exc.status != HTTPStatus.NOT_FOUND:
            raise
        config, sha, error = None, None, None
    else:
        sha = doc.get("sha")
        raw = base64.b64decode(doc.get("content") or "").decode("utf-8")
        try:
            config = json.loads(raw)
            error = None
        except ValueError:
            config, error = None, "The current file is not valid JSON"
    pulls = github.call(f"/repos/{repo}/pulls?state=open&per_page=100")
    pending = [{"number": p["number"], "title": p["title"], "url": p["html_url"]}
               for p in pulls if str((p.get("head") or {}).get("ref", "")).startswith(BRANCH_PREFIX)]
    return {"repo": repo, "branch": branch, "path": path, "config": config, "sha": sha, "error": error,
            "pending": pending}


def secret_status(github, repo, config):
    """Whether each Actions secret the configured models need exists (True/False), or None when unknown.

    Only the secret's metadata is read (the token needs the Secrets read permission); values never leave GitHub.
    The workflows name each secret after the variable the model reads, as the Action inputs do.
    """
    models = (config or {}).get("models") if isinstance(config, dict) else None
    names = sorted({m.get("api_key_env") for m in models or [] if isinstance(m, dict)
                    and m.get("api_key_env") in BASE_CONFIG_KEY_ENVS and m.get("api_key_env")})
    status = {}
    for name in names:
        try:
            github.call(f"/repos/{repo}/actions/secrets/{name}")
            status[name] = True
        except PanelError as exc:
            status[name] = False if exc.status == HTTPStatus.NOT_FOUND else None
    return status


APP_SECRET, APP_VARIABLE = "CODEMURPHY_APP_PRIVATE_KEY", "CODEMURPHY_APP_CLIENT_ID"


def app_identity(github, repo):
    """Whether the GitHub App settings that make reviews appear as codemurphy[bot] exist (True/False/None).

    Metadata only: the secret's value never leaves GitHub, and the variable's value is not returned.
    """
    status = {}
    for key, path in (("private_key", f"/repos/{repo}/actions/secrets/{APP_SECRET}"),
                      ("client_id", f"/repos/{repo}/actions/variables/{APP_VARIABLE}")):
        try:
            github.call(path)
            status[key] = True
        except PanelError as exc:
            status[key] = False if exc.status == HTTPStatus.NOT_FOUND else None
    return status


def _new_providers(old, new):
    """Providers the proposed config uses that need a newer Action and that the current one does not use."""
    def used(config):
        models = config.get("models") if isinstance(config, dict) else None
        return {m.get("provider") for m in models or [] if isinstance(m, dict) and isinstance(m.get("provider"), str)}
    return sorted((used(new) - used(old)) & set(installer.PROVIDER_SINCE))


def workflow_change(github, repo, branch, providers, release):
    """(new text, sha, warning) of the caller workflow so that it can use `providers`."""
    path = installer.WORKFLOW_PATH
    try:
        doc = github.call(f"{_contents_path(repo, path)}?ref={quote(branch)}")
    except PanelError as exc:
        if exc.status != HTTPStatus.NOT_FOUND:
            raise
        return None, None, (f"Não achei {path}: o workflow que chama o CodeMurphy precisa passar "
                            + ", ".join(installer.PROVIDERS[p][1] for p in providers)
                            + " e fixar uma versão que conheça o provedor.")
    text = base64.b64decode(doc.get("content") or "").decode("utf-8")
    try:
        updated = installer.upgrade_workflow(text, providers, release())
    except installer.InstallError as exc:
        raise PanelError(str(exc), exc.status) from None
    return (updated if updated != text else None), doc.get("sha"), None


def propose_change(github, repo, path, config, summary="", now=None, release=None):
    """Opens the pull request with the new config. When it brings a provider the installed Action may not know, the
    same pull request updates the caller workflow; `release` returns the CodeMurphy release to pin."""
    content = validate_config(config)
    current = read_repo(github, repo, path)
    if current["config"] == config:
        raise PanelError("Nothing changed")
    base = current["branch"]
    providers = _new_providers(current["config"], config)
    workflow, workflow_sha, warning = (workflow_change(github, repo, base, providers, release)
                                       if providers and release else (None, None, None))
    head = github.call(f"/repos/{repo}/git/ref/heads/{quote(base)}")["object"]["sha"]
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    branch = f"{BRANCH_PREFIX}{stamp}"
    github.call(f"/repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": head})
    summary = " ".join(str(summary or "").split())[:200]
    title = f"chore(codemurphy): {summary}" if summary else "chore(codemurphy): update review models"
    body = {"message": title, "branch": branch,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii")}
    if current["sha"]:
        body["sha"] = current["sha"]
    if workflow:
        github.call(_contents_path(repo, installer.WORKFLOW_PATH), "PUT", {
            "message": "ci(codemurphy): pass the key of " + ", ".join(providers), "branch": branch, "sha": workflow_sha,
            "content": base64.b64encode(workflow.encode("utf-8")).decode("ascii")})
    github.call(_contents_path(repo, path), "PUT", body)
    pull = github.call(f"/repos/{repo}/pulls", "POST", {
        "title": title, "head": branch, "base": base,
        "body": "Change proposed from the CodeMurphy panel. The Action reads the configuration from the base "
                f"branch, so it takes effect once this pull request is merged.\n\nFile: `{path}`"
                + (f"\n\n`{installer.WORKFLOW_PATH}` changes too: the review step now receives the key of "
                   f"{', '.join(providers)}, on a CodeMurphy release that knows it." if workflow else "")
                + (f"\n\n**Atenção:** {warning}" if warning else "")})
    result = {"number": pull["number"], "url": pull["html_url"], "branch": branch}
    return {**result, "workflow": bool(workflow), "warning": warning} if providers else result


# --- Metrics ------------------------------------------------------------------------------------

def event_filter(days, repo=None):
    if type(days) is not int or not 1 <= days <= 90:
        raise PanelError("days must be from 1 to 90")
    if repo is not None and not REPO.fullmatch(repo):
        raise PanelError("Invalid repository")
    where = f"timestamp > now() - INTERVAL {days} DAY"
    if repo:
        where += f" AND properties.repo = '{repo}'"
    return where


def metric_queries(days, repo=None):
    where = event_filter(days, repo)
    review = f"event = 'codemurphy review' AND {where}"
    model = f"event = 'codemurphy model run' AND {where}"
    # A failed verifier can report checked candidates without any verdict.
    verified = ("toFloat(properties.failed_requests) = 0 AND toFloat(properties.verification_checked) > 0 "
                "AND properties.verification_confirmed IS NOT NULL")
    return {
        "summary": f"""SELECT count() AS runs,
            round(quantile(0.5)(toFloat(properties.duration_ms)) / 1000, 1) AS p50_seconds,
            round(quantile(0.9)(toFloat(properties.duration_ms)) / 1000, 1) AS p90_seconds,
            round(quantile(0.95)(toFloat(properties.duration_ms)) / 1000, 1) AS p95_seconds,
            round(sum(toFloat(properties.estimated_usd)), 4) AS usd,
            sum(toFloat(properties.input_tokens)) + sum(toFloat(properties.output_tokens)) AS tokens,
            sum(toFloat(properties.findings_total)) AS findings,
            round(100 * countIf(properties.outcome = 'incomplete') / nullIf(count(), 0), 1) AS incomplete_pct,
            round(100 * sum(toFloat(properties.reviewed_lines) + coalesce(toFloat(properties.reused_lines), 0)) /
                nullIf(sum(toFloat(properties.eligible_lines)), 0), 1) AS prepared_pct,
            sumIf(toFloat(properties.verification_checked), {verified}) AS checked,
            sumIf(toFloat(properties.verification_confirmed), {verified}) AS confirmed
            FROM events WHERE {review}""",
        "models": f"""SELECT properties.model AS model, properties.role AS role, count() AS runs,
            round(100 * sum(toFloat(properties.failed_requests)) / nullIf(sum(toFloat(properties.requests)), 0), 1)
                AS failure_pct,
            round(quantile(0.5)(toFloat(properties.wall_ms)) / 1000, 1) AS p50_seconds,
            round(quantile(0.9)(toFloat(properties.wall_ms)) / 1000, 1) AS p90_seconds,
            round(quantile(0.95)(toFloat(properties.wall_ms)) / 1000, 1) AS p95_seconds,
            sum(toFloat(properties.input_tokens)) AS input_tokens, sum(toFloat(properties.output_tokens)) AS output_tokens,
            round(sum(toFloat(properties.estimated_usd)), 4) AS usd, sum(toFloat(properties.findings)) AS findings
            FROM events WHERE {model} GROUP BY model, role ORDER BY usd DESC LIMIT 50""",
    }


def read_metrics(posthog, token, days, repo=None, request=None, queries=None):
    if not posthog or not token:
        return {"configured": False}
    request = request or json_request
    url = f"{posthog['host']}/api/projects/{posthog['project_id']}/query/"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
               "User-Agent": "codemurphy-panel"}
    result = {"configured": True, "days": days, "repo": repo}
    for name, sql in (queries or metric_queries(days, repo)).items():
        try:
            reply = request(url, method="POST", headers=headers, body={"query": {"kind": "HogQLQuery", "query": sql}},
                            timeout=30, limit=4_000_000)
        except RequestError as exc:
            raise PanelError(f"PostHog {exc}", HTTPStatus.BAD_GATEWAY) from None
        result[name] = {"columns": reply.get("columns") or [], "rows": reply.get("results") or []}
    return result


# --- HTTP ---------------------------------------------------------------------------------------

class Panel:
    def __init__(self, settings, github=None, posthog_token=None, metrics_request=None, install_secrets=None,
                 judge_keys=None, judge=None, catalog_request=None):
        self.settings = settings
        self.github = github or GitHubClient(_secret("github-token", "CODEMURPHY_PANEL_GITHUB_TOKEN"))
        self.posthog_token = posthog_token if posthog_token is not None else _secret(
            "posthog-key", "POSTHOG_PERSONAL_API_KEY")
        self.metrics_request = metrics_request
        # Values the installer may copy into a repository's Actions secrets; they never reach the page.
        if install_secrets is None:
            install_secrets = {installer.APP_SECRET: _secret("app-private-key", "CODEMURPHY_APP_PRIVATE_KEY"),
                               installer.POSTHOG_SECRET: _secret("posthog-project-key", "CODEMURPHY_POSTHOG_KEY")}
        self.install_secrets = {k: v for k, v in install_secrets.items() if v}
        # Provider keys for ad hoc evaluations; like the others, they never reach the page.
        if judge_keys is None:
            judge_keys = {env: _secret(env.lower().replace("_", "-"), env) for env, _ in installer.PROVIDERS.values()}
        self.evaluator = evaluator.Evaluator(self.github, {k: v for k, v in judge_keys.items() if v}, provider=judge,
                                             bot=self.app_slug + "[bot]")
        self.inspect = runs.Inspector(self.github)
        self.catalog_request = catalog_request

    @property
    def install_settings(self):
        return self.settings.get("install") or installer.load_install_settings(None)

    @property
    def app_slug(self):
        return (self.install_settings["app"] or {}).get("slug") or "codemurphy"

    def install_repo(self, value):
        """A repository the wizard may install on: any the token can push to, within install.owners when set."""
        if not repo_name(value):
            raise PanelError("Choose a repository (owner/name)")
        owners = self.install_settings["owners"]
        if owners and value.split("/")[0].lower() not in owners:
            raise PanelError("Repository outside the owners allowed for installation", HTTPStatus.FORBIDDEN)
        return value

    def install_options(self):
        app = self.install_settings["app"] or {}
        return {"presets": {k: {"label": v["label"], "provider": v["provider"], "model": v["model"]}
                            for k, v in installer.PRESETS.items()},
                "providers": {k: v[0] for k, v in installer.PROVIDERS.items()},
                "runners": list(RUNNERS), "owners": self.install_settings["owners"],
                "app_slug": self.app_slug,
                "panel_has": {"app_private_key": installer.APP_SECRET in self.install_secrets,
                              "app_client_id": bool(app.get("client_id")),
                              "posthog_project_key": installer.POSTHOG_SECRET in self.install_secrets},
                "posthog_ingest": _ingest_host(self.settings["posthog"])}

    def install_release(self):
        try:
            return installer.resolve_release(self.github, __version__, self.install_settings["action"])
        except installer.InstallError as exc:
            raise PanelError(str(exc), exc.status) from None

    def install_post(self, path, body):
        try:
            opts = installer.normalize(body.get("options"))
        except installer.InstallError as exc:
            raise PanelError(str(exc), exc.status) from None
        self.install_repo(opts["repo"])
        validate_config(installer.build_config(opts))
        release = self.install_release()
        try:
            installer.require_release(release, [m["provider"] for m in (opts["primary"], opts["verifier"]) if m])
            if path == "/api/install/preview":
                meta = self.github.call(f"/repos/{opts['repo']}")
                branch = meta["default_branch"]
                return {"release": release, "branch": branch,
                        "workflow": installer.render_workflow(opts, release, branch, self.app_slug,
                                                              public=not meta.get("private", True)),
                        "config": json.dumps(installer.build_config(opts), indent=2, ensure_ascii=False) + "\n"}
            return installer.install(self.github, opts, release, app=self.install_settings["app"],
                                     panel_secrets=self.install_secrets)
        except installer.InstallError as exc:
            raise PanelError(str(exc), exc.status) from None

    def models(self, body):
        """The live model list of a provider. A typed key narrows it to what that key can use and is not kept."""
        provider = body.get("provider")
        if not isinstance(provider, str):
            raise PanelError("Escolha um provedor")
        return {"models": catalog.list_models(provider, _typed_key(body.get("key")), self.catalog_request)}

    def store_key(self, body):
        """Stores one provider key in the Actions secrets of a repository, sealed; the panel keeps no copy."""
        repo, name, key = self.repo(body.get("repo")), body.get("name"), _typed_key(body.get("value"))
        providers = {env: provider for provider, (env, _) in installer.PROVIDERS.items()}
        if not isinstance(name, str) or name not in providers:
            raise PanelError("O painel não grava esse segredo")
        if not key:
            raise PanelError("Cole a chave")
        warning = None
        if providers[name] in catalog.URLS:
            try:
                catalog.list_models(providers[name], key, self.catalog_request)
            except PanelError as exc:
                if exc.status == HTTPStatus.UNAUTHORIZED:
                    raise
                # A valid key may be unable to read the list (service accounts), and the provider may be down.
                warning = f"não consegui conferir a chave: {exc}"
        [step] = installer.store_secrets(self.github, repo, {name: key})
        if not step["ok"]:
            raise PanelError(f"O GitHub não gravou o segredo: {step['error']}", HTTPStatus.BAD_GATEWAY)
        return {"name": name, "warning": warning}

    def allowed_host(self, header):
        if not header:
            return False
        host = header.rsplit(":", 1)[0] if not header.startswith("[") else header.split("]")[0][1:]
        host = host.rstrip(".").lower()
        try:
            ipaddress.ip_address(host)
            return True  # Addresses cannot be rebound; tailnet and loopback IPs reach the panel directly.
        except ValueError:
            pass
        # Exact names only: a DNS rebinding page brings a name of its own.
        return host in {h.lower().rstrip(".") for h in self.settings["allowed_hosts"]} | {"localhost"}

    def repo(self, value):
        owners = self.install_settings["owners"]
        # Repositories installed by the wizard (within install.owners) can be edited without a panel restart.
        if value not in self.settings["repos"] and not (
                owners and repo_name(value) and value.split("/")[0].lower() in owners):
            raise PanelError("Repository not allowed in this panel", HTTPStatus.FORBIDDEN)
        return value

    def config_path(self, repo):
        return self.settings["config_paths"].get(repo, self.settings["config_path"])

    def period(self, query):
        """The validated days and repository of a request; no repository means all of them."""
        try:
            days = int((query.get("days") or ["30"])[0])
        except ValueError:
            raise PanelError("days must be a number") from None
        repo = (query.get("repo") or [""])[0] or None
        if repo:
            self.repo(repo)
        event_filter(days, repo)
        return days, repo

    def telemetry(self, days, repo, *names):
        """The named run queries, and why PostHog could not answer. GitHub data is shown either way."""
        queries = {k: v for k, v in runs.telemetry_queries(event_filter(days, repo)).items() if k in names}
        try:
            return read_metrics(self.settings["posthog"], self.posthog_token, days, repo, self.metrics_request,
                                queries), None
        except PanelError as exc:
            return {}, str(exc)

    def activity(self, path, query):
        days, repo = self.period(query)
        repos = [repo] if repo else self.settings["repos"]
        if path == "/api/runs":
            telemetry, warning = self.telemetry(days, repo, "runs")
            return {**runs.list_runs(self.github, repos, days, telemetry.get("runs")), "telemetry_error": warning}
        telemetry, warning = self.telemetry(days, repo, "errors")
        history = runs.list_runs(self.github, repos, days)
        return {**runs.group_errors(self.github, self.inspect, history, telemetry.get("errors"), self.config_path),
                "telemetry_error": warning}

    def run_detail(self, query):
        repo = self.repo((query.get("repo") or [""])[0])
        run_id = (query.get("id") or [""])[0]
        if not re.fullmatch(r"[0-9]{1,18}", run_id):
            raise PanelError("Invalid run id")
        run = runs.read_run(self.github, repo, run_id)
        report = self.evaluator.report(repo, run_id)
        return {"run": run, **self.inspect(run), "report": evaluator.summary(report) if report else None}

    def get(self, path, query):
        if path == "/api/state":
            return {"version": __version__, "repos": self.settings["repos"], "runners": list(RUNNERS),
                    "config_path": self.settings["config_path"], "config_paths": self.settings["config_paths"],
                    "dashboard_url": self.settings["dashboard_url"],
                    "metrics": bool(self.settings["posthog"] and self.posthog_token),
                    "github": bool(self.github.token)}
        if path == "/api/install/options":
            return self.install_options()
        if path == "/api/install/repos":
            return {"repos": installer.list_repos(self.github, self.install_settings["owners"]),
                    "managed": self.settings["repos"]}
        if path == "/api/install/inspect":
            repo = self.install_repo((query.get("repo") or [""])[0])
            data = installer.inspect(self.github, repo)
            try:
                data["release"] = self.install_release()
            except PanelError as exc:
                data["release"], data["release_error"] = None, str(exc)
            return data
        if path == "/api/config":
            repo = self.repo((query.get("repo") or [""])[0])
            data = read_repo(self.github, repo, self.config_path(repo))
            data["secrets"] = secret_status(self.github, repo, data["config"])
            data["identity"] = app_identity(self.github, repo)
            return data
        if path == "/api/secret":
            repo, name = self.repo((query.get("repo") or [""])[0]), (query.get("name") or [""])[0]
            return {"secrets": secret_status(self.github, repo, {"models": [{"api_key_env": name}]})}
        if path in ("/api/runs", "/api/errors"):
            return self.activity(path, query)
        if path == "/api/run":
            return self.run_detail(query)
        if path == "/api/evaluate/options":
            return self.evaluator.options()
        if path == "/api/metrics":
            days, repo = self.period(query)
            return read_metrics(self.settings["posthog"], self.posthog_token, days, repo, self.metrics_request)
        raise PanelError("Not found", HTTPStatus.NOT_FOUND)

    def post(self, path, body):
        if path == "/api/validate":
            validate_config(body.get("config"))
            return {"ok": True}
        if path == "/api/propose":
            repo = self.repo(body.get("repo"))
            return propose_change(self.github, repo, self.config_path(repo),
                                  body.get("config"), body.get("summary", ""), release=self.install_release)
        if path == "/api/models":
            return self.models(body)
        if path == "/api/secret":
            return self.store_key(body)
        if path == "/api/evaluate":
            target = evaluator.target(body.get("target"))
            if target["repo"]:
                self.repo(target["repo"])
            return self.evaluator.run(target, body.get("judge"), body.get("focus"))
        if path in ("/api/install", "/api/install/preview"):
            return self.install_post(path, body)
        raise PanelError("Not found", HTTPStatus.NOT_FOUND)


def _typed_key(value):
    """A key typed on the page, or None. It becomes an HTTP header, so only visible ASCII is accepted."""
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[\x21-\x7e]{8,4000}", value.strip()):
        raise PanelError("A chave tem caracteres inválidos ou é curta demais")
    return value.strip()


def _ingest_host(posthog):
    """The capture host that matches the panel's PostHog app host (us/eu cloud), for the Action's posthog-host."""
    host = (posthog or {}).get("host") or "https://us.posthog.com"
    return {"https://us.posthog.com": "https://us.i.posthog.com",
            "https://eu.posthog.com": "https://eu.i.posthog.com"}.get(host, host)


def make_handler(panel, log=True):
    class Handler(BaseHTTPRequestHandler):
        server_version = "codemurphy-panel"
        sys_version = ""

        def log_message(self, fmt, *args):
            if log:
                sys.stderr.write("panel: " + redact(fmt % args) + "\n")

        def send(self, status, payload, content_type="application/json; charset=utf-8"):
            data = payload if isinstance(payload, bytes) else (
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for key, value in SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def guard(self):
            if not panel.allowed_host(self.headers.get("Host")):
                raise PanelError("Unknown host", HTTPStatus.MISDIRECTED_REQUEST)

        def dispatch(self, method):
            try:
                self.guard()
                url = urlsplit(self.path)
                if method == "GET":
                    if url.path in STATIC:
                        name, kind = STATIC[url.path]
                        return self.send(HTTPStatus.OK, (WEB_DIR / name).read_bytes(), kind)
                    if not url.path.startswith("/api/"):
                        raise PanelError("Not found", HTTPStatus.NOT_FOUND)
                    return self.send(HTTPStatus.OK, panel.get(url.path, parse_qs(url.query)))
                # Cross-site pages cannot send a custom header without a CORS preflight, which is refused.
                if self.headers.get(CSRF_HEADER) != "1" or not (self.headers.get("Content-Type") or "").startswith(
                        "application/json"):
                    raise PanelError("Missing panel request header", HTTPStatus.FORBIDDEN)
                origin = self.headers.get("Origin")
                if origin and not panel.allowed_host(urlsplit(origin).netloc):
                    raise PanelError("Cross-origin request refused", HTTPStatus.FORBIDDEN)
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_BODY:
                    raise PanelError("Request body too large or empty", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                try:
                    body = json.loads(self.rfile.read(size))
                except ValueError:
                    raise PanelError("Invalid JSON body") from None
                if not isinstance(body, dict):
                    raise PanelError("The body must be a JSON object")
                return self.send(HTTPStatus.OK, panel.post(url.path, body))
            except PanelError as exc:
                return self.send(exc.status, {"error": redact(str(exc))})
            except (KeyError, TypeError, ValueError, OSError):
                return self.send(HTTPStatus.BAD_GATEWAY, {"error": "Unexpected answer from an upstream service"})

        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def do_PUT(self):
            self.send(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "Method not allowed"})

        do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    return Handler


def serve(settings, panel=None):
    panel = panel or Panel(settings)
    server = ThreadingHTTPServer((settings["listen"], settings["port"]), make_handler(panel))
    print(f"CodeMurphy panel on http://{settings['listen']}:{settings['port']}/", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def _command(args):
    settings = load_settings(Path(args.config).read_text(encoding="utf-8"))
    if args.port:
        settings["port"] = args.port
    serve(settings)
    return 0


def add_command(sub):
    parser = sub.add_parser("panel", help="Serve the private panel: metrics and model settings by pull request")
    parser.add_argument("--config", required=True, help="Panel settings JSON (repos, PostHog project, hosts)")
    parser.add_argument("--port", type=int, help="Override the port of the settings")
    parser.set_defaults(handler=_command)
