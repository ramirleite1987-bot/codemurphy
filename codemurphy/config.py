"""Validated configuration shared by the CLI and the GitHub integration."""
from dataclasses import dataclass
import json
import math
from pathlib import PurePosixPath
import re
from urllib.parse import urlsplit

RUBRIC = {
    "security": "Authentication, tenant isolation, injection, unsafe defaults, sensitive data.",
    "correctness": "Behavior regressions, data integrity, state transitions, compatibility.",
    "scalability": "Unbounded work, N+1 calls, contention, timeouts and backpressure.",
    "clarity": "Specific ambiguity that makes a defect likely or the change hard to maintain.",
    "tests": "A specific changed behavior with a missing or ineffective regression test.",
    "edge-cases": "Empty inputs, limits, races, retries, time zones and failure paths.",
}
SEVERITIES = ("low", "medium", "high", "critical")
# Where the caller workflow runs the review jobs. The settings action (settings/action.yml) maps each name to
# fixed runner labels, so a config can only choose among these.
RUNNERS = ("github", "vps", "vps-review")
# What a finding needs from the second reviewer to be published (review.verify_policy).
VERIFY_POLICIES = ("confirm", "refute")
# Kinds of files review.skip_files keeps away from the models, by path; the first kind that matches counts. Names that
# source code also uses ("spec", "fixtures", "build", "dist") are not here: a project can put them in review.exclude.
SKIP_FILES = {
    "generated": ("**/package-lock.json", "**/npm-shrinkwrap.json", "**/yarn.lock", "**/pnpm-lock.yaml", "**/bun.lock",
                  "**/deno.lock", "**/Cargo.lock", "**/poetry.lock", "**/uv.lock", "**/pdm.lock", "**/Pipfile.lock",
                  "**/Gemfile.lock", "**/composer.lock", "**/go.sum", "**/gradle.lockfile", "**/packages.lock.json",
                  "**/Podfile.lock", "**/Package.resolved", "**/pubspec.lock", "**/mix.lock", "**/flake.lock",
                  "**/.terraform.lock.hcl", "**/*.min.js", "**/*.min.css", "**/*.js.map", "**/*.css.map", "**/*.snap",
                  "**/__snapshots__/**", "**/__generated__/**", "**/generated/**", "**/*.generated.*", "**/*.gen.*",
                  "**/*_generated.*", "**/*.pb.go", "**/*.pb.cc", "**/*.pb.h", "**/*_pb2.py", "**/*_pb2.pyi",
                  "**/*_pb2_grpc.py", "**/*_pb.js", "**/*_pb.ts", "**/*_pb.d.ts", "**/*.g.dart", "**/*.freezed.dart",
                  "**/*.g.cs", "**/*.designer.cs", "**/node_modules/**", "**/third_party/**", "vendor/**"),
    "tests": ("**/tests/**", "**/test/**", "**/__tests__/**", "**/__mocks__/**", "**/__fixtures__/**", "**/testdata/**",
              "**/e2e/**", "**/*.test.*", "**/*.spec.*", "**/*.e2e.*", "**/*.cy.*", "**/conftest.py", "**/test_*.py",
              "**/*_test.py", "**/*_test.go", "**/*_test.rb", "**/*_spec.rb", "**/*_test.dart", "**/*_test.exs",
              "**/*Test.java", "**/*Tests.java", "**/*Test.kt", "**/*Test.php", "**/*Tests.cs", "**/*Tests.swift"),
}
# GitHub review modes the caller workflow can pass to the Action (workflow.review_mode).
WORKFLOW_REVIEW_MODES = ("comment", "approve-reject")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9_.-]{1,100}\Z")
SHA = re.compile(r"[a-f0-9]{40}\Z")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}\Z")
# Credential variables a base-branch config may name: the ones the GitHub Action exposes.
BASE_CONFIG_KEY_ENVS = frozenset({None, "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                                  "OPENROUTER_API_KEY", "CLINE_API_KEY", "OPENCODE_API_KEY",
                                  "CODEMURPHY_MODEL_API_KEY"})


class ConfigError(ValueError):
    pass


def obj(value, fields, label):
    if not isinstance(value, dict):
        raise ConfigError(f"{label} must be an object")
    unknown = value.keys() - set(fields.split())
    if unknown:
        raise ConfigError(f"Unknown {label} keys: {', '.join(sorted(unknown))}")
    return value


def string(value, label, limit=4000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ConfigError(f"{label} must be a non-empty string of at most {limit} characters")
    return value


def integer(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{label} must be an integer from {low} to {high}")
    return value


def array(value, label, limit):
    if not isinstance(value, list) or len(value) > limit:
        raise ConfigError(f"{label} must be an array of at most {limit} items")
    return value


def number(value, label, low, high):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ConfigError(f"{label} must be a finite number from {low} to {high}")
    return value


def repo_name(value):
    return isinstance(value, str) and bool(REPO.fullmatch(value)) and value.split("/")[1] not in (".", "..")


def safe_path(path):
    return (isinstance(path, str) and bool(path) and len(path) <= 1024 and
            not any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in path) and
            "\\" not in path and all(p not in ("", ".", "..") for p in path.split("/")))


def sensitive_path(path):
    if not safe_path(path):
        return True
    parts = PurePosixPath(path.lower()).parts
    name = parts[-1]
    return (any(p in {".git", ".ssh", ".aws", ".gnupg"} for p in parts) or
            name in {"id_rsa", "id_ed25519", ".netrc", ".npmrc", ".pypirc", "credentials.json",
                     "secrets.json", "secrets.yaml", "secrets.yml"} or
            name == ".env" or name.startswith(".env.") or
            name.endswith((".pem", ".p12", ".pfx", ".key", ".keystore")))


def _path_regex(pattern):
    """* stays inside a segment; ** can span segments, including zero."""
    pieces = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    replacements = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return "".join(replacements.get(p, re.escape(p)) for p in pieces)


def match_path(path, pattern):
    return bool(re.fullmatch(_path_regex(pattern), path))


_SKIP_PATHS = {kind: re.compile("|".join(map(_path_regex, patterns))) for kind, patterns in SKIP_FILES.items()}


def is_test(path):
    """Whether a path is named like a test, with or without review.skip_files."""
    return bool(_SKIP_PATHS["tests"].fullmatch(path))


# Reasoning effort a model may be asked for. Reasoning tokens count against
# max_output_tokens, so a reasoning model left at its default can end a batch
# at the output limit before it writes the review.
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high")
# Reasoning models such as the Cline Pass DeepSeek can spend 30-40k tokens thinking about a
# 3000-character batch before they answer, so the ceiling leaves room for that.
MAX_OUTPUT_TOKENS = 128000


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    model: str
    base_url: str
    api_key_env: str | None
    input_usd_per_million: float | None
    output_usd_per_million: float | None
    max_output_tokens: int
    token_parameter: str
    json_mode: bool
    json_schema: bool
    temperature: float | None
    reasoning_effort: str | None = None


@dataclass(frozen=True)
class Linked:
    id: str
    commit: str
    files: tuple[str, ...]
    repo: str | None
    local: str | None


@dataclass(frozen=True)
class Excerpt:
    path: str
    anchor: str
    lines: int
    applies_to: tuple[str, ...]


@dataclass(frozen=True)
class Explore:
    """context.explore: how far the reviewer may look around the repository, for each batch of the diff."""
    rounds: int = 12
    max_chars: int = 120_000


@dataclass(frozen=True)
class Learn:
    """review.learn_from_replies: which answered findings of earlier reviews each batch may see."""
    days: int = 90
    max_items: int = 6


@dataclass(frozen=True)
class LargeChanges:
    """review.large_changes: extra passes for a change of at least `min_lines` eligible lines."""
    min_lines: int = 200
    # One request over the whole diff lists the risks that each batch must check.
    plan: bool = True
    # The primary model looks again at every batch, knowing what was already reported.
    second_round: bool = False


# Points a confirmed finding takes off the 0-100 approval score, by severity.
DEFAULT_PENALTIES = (("low", 2), ("medium", 10), ("high", 30), ("critical", 100))


@dataclass(frozen=True)
class Approval:
    """Score gate for approve-reject: approve only at min_score or above with earlier threads addressed."""
    min_score: int = 80
    penalties: tuple[tuple[str, int], ...] = DEFAULT_PENALTIES
    # Unresolved threads must be addressed: resolved, fixed in the code, or answered (CodeMurphy's own threads).
    require_addressed: bool = True
    # Threads opened by human reviewers count too; only resolving them clears them.
    human_threads: bool = True
    # Ask the primary model whether a CodeMurphy thread was answered or fixed when GitHub cannot tell.
    check_threads: bool = True
    # Keep the second reviewer (review.verify_with) mandatory for a verdict. False allows a single model.
    require_verifier: bool = True

    def penalty(self, severity):
        return dict(self.penalties)[severity]


@dataclass(frozen=True)
class Config:
    models: tuple[Model, ...] = ()
    primary: str | None = None
    categories: tuple[str, ...] = tuple(RUBRIC)
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    include_pr_text: bool = True
    language: str = "English"
    instructions: str = ""
    rules: tuple[tuple[tuple[str, ...], str], ...] = ()
    min_severity: str = "medium"
    min_confidence: float = 0.70
    max_comments: int = 12
    structured_comments: bool = False
    anchored_evidence: bool = False
    verify_with: str | None = None
    chunk_chars: int = 14000
    max_diff_chars: int = 80000
    max_context_chars: int = 8000
    max_batches: int = 12
    max_parallel: int = 4
    timeout: int = 75
    # Seconds the whole model review may take; 0 means only the per-request timeout applies.
    deadline: int = 0
    # GitHub only: above this many changed lines a PR gets the deterministic check only (0: no limit).
    max_changed_lines: int = 0
    # GitHub only: PRs opened by a bot account, or carrying this label, are skipped.
    skip_bots: bool = False
    skip_label: str = ""
    # GitHub only: at most this many reviews of one PR by the publisher per hour (0: no limit).
    max_reviews_per_hour: int = 0
    files: tuple[str, ...] = ()
    linked: tuple[Linked, ...] = ()
    excerpts: tuple[Excerpt, ...] = ()
    verify_paths: tuple[str, ...] = ()
    github_suggestions: bool = False
    python_files: tuple[str, ...] = ()
    explore: Explore | None = None
    # "confirm" publishes only what the verifier proves; "refute" drops only what it disproves with a real line.
    verify_policy: str = "confirm"
    # Ask the model once to correct findings rejected for a wrong line, citation or format.
    repair_findings: bool = False
    # Put related files (a test and its subject, a module and who imports it) in the same batch when they fit.
    group_files: bool = False
    # Add the built-in checklist of each language in the batch to the policy.
    checklists: bool = False
    large_changes: LargeChanges | None = None
    # Settings for the caller workflow, kept here so the panel can change them by pull request:
    # workflow.review turns the model review on or off; workflow.runner picks where the jobs run.
    workflow_review: bool = True
    workflow_runner: str | None = None
    # workflow.publish posts the review on the PR (false: observation only); workflow.review_mode picks
    # comment or approve-reject. The settings action hands both to the review job.
    workflow_publish: bool = False
    workflow_review_mode: str = "comment"
    # review.approval: score-based verdicts in approve-reject mode (None keeps "any finding requests changes").
    approval: Approval | None = None
    # GitHub only: show the reviewer what maintainers replied to its earlier findings (None: off).
    learn: Learn | None = None
    # The verifier reads the files of the findings it checks, without letting the whole review look around.
    verify_files: bool | str = False
    # Kinds of files (SKIP_FILES) the models do not review; the credential check still reads them.
    skip_files: tuple[str, ...] = ()
    # Name each file of a batch once, instead of in every line of its diff.
    compact_diff: bool = False
    # Review a batch in halves when the model gives no answer to the whole.
    split_batches: bool = False
    # GitHub only: keep the result of files that did not change since the last review of the same PR.
    reuse_unchanged: bool = False

    def excluded(self, path):
        return (sensitive_path(path) or
                (bool(self.include) and not any(match_path(path, pattern) for pattern in self.include)) or
                self.explicitly_excluded(path))

    def explicitly_excluded(self, path):
        return any(match_path(path, pattern) for pattern in self.exclude)

    def skipped(self, path):
        """Which kind of review.skip_files a path is, or None."""
        return next((kind for kind, paths in _SKIP_PATHS.items() if kind in self.skip_files and paths.fullmatch(path)),
                    None)

    def matched_rules(self, paths):
        matches = []
        paths = sorted(set(paths))
        for index, (patterns, text) in enumerate(self.rules, 1):
            matching = [path for path in paths if any(match_path(path, pattern) for pattern in patterns)]
            if matching:
                matches.append((index, patterns, text, matching))
        return matches

    def same_model_verifier(self):
        """Whether the second reviewer is the primary model again: a second look, not an independent opinion."""
        names = {model.id: model.model.casefold() for model in self.models}
        return self.verify_with is not None and names[self.verify_with] == names[self.primary]

    def instructions_for(self, paths):
        return tuple((patterns, text) for _, patterns, text, _ in self.matched_rules(paths))


def _model(value):
    m = obj(value, "id provider model base_url api_key_env input_usd_per_million "
                   "output_usd_per_million max_output_tokens token_parameter json_mode json_schema temperature "
                   "reasoning_effort", "model")
    identifier = string(m.get("id"), "model.id", 64)
    if not LABEL.fullmatch(identifier) or identifier in {"static", "combined", "published-primary"}:
        raise ConfigError("Invalid or reserved model.id")
    provider = m.get("provider", "openai-compatible")
    endpoints = {
        "openai-compatible": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
        "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
        "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
        "cline": ("https://api.cline.bot/api/v1", "CLINE_API_KEY"),
        # Go serves every text model through Chat Completions, translating when the model speaks another API.
        "opencode-go": ("https://opencode.ai/inference/go/openai/v1", "OPENCODE_API_KEY"),
    }
    official = {"openrouter": "OpenRouter", "cline": "Cline", "opencode-go": "OpenCode Go"}
    if not isinstance(provider, str) or provider not in endpoints:
        raise ConfigError("model.provider must be openai-compatible, anthropic, openrouter, cline or opencode-go")
    anthropic = provider == "anthropic"
    default_url, default_key_env = endpoints[provider]
    url = string(m.get("base_url", default_url), "model.base_url", 500).rstrip("/")
    try:
        u = urlsplit(url)
        if (not u.hostname or u.username is not None or u.password is not None or
                u.query or u.fragment or any(ord(c) <= 32 for c in url) or
                not (u.scheme == "https" or
                     u.scheme == "http" and u.hostname in {"localhost", "127.0.0.1", "::1"})):
            raise ValueError
        _ = u.port
    except ValueError:
        raise ConfigError("model.base_url must be HTTPS (HTTP is allowed on loopback only)") from None
    key_env = m.get("api_key_env", default_key_env)
    if provider in official and (url != default_url or key_env is None):
        raise ConfigError(f"{official[provider]} requires its official base URL "
                          "and an API key environment variable")
    if key_env is not None and (not isinstance(key_env, str) or not ENV.fullmatch(key_env)):
        raise ConfigError("model.api_key_env must be an environment variable name or null")
    if key_env in ("GITHUB_TOKEN", "GH_TOKEN", "CODEMURPHY_GITHUB_TOKEN", "CODEMURPHY_CONTEXT_TOKEN"):
        raise ConfigError("GitHub credential environment variables are reserved for repository access")
    if key_env == "CODEMURPHY_POSTHOG_KEY":
        raise ConfigError("The telemetry credential environment variable is reserved for PostHog")
    key_hosts = {"OPENAI_API_KEY": "api.openai.com", "ANTHROPIC_API_KEY": "api.anthropic.com",
                 "GEMINI_API_KEY": "generativelanguage.googleapis.com", "OPENROUTER_API_KEY": "openrouter.ai",
                 "CLINE_API_KEY": "api.cline.bot", "OPENCODE_API_KEY": "opencode.ai"}
    if key_env in key_hosts and (u.scheme != "https" or u.hostname != key_hosts[key_env] or
                                 u.port not in (None, 443)):
        raise ConfigError("Use a dedicated API key environment variable for a custom provider URL")
    token_default = "max_completion_tokens" if url == "https://api.openai.com/v1" else "max_tokens"
    param = m.get("token_parameter", token_default)
    if param not in ("max_completion_tokens", "max_tokens") or anthropic and param != "max_tokens":
        raise ConfigError("Unsupported model.token_parameter")
    json_mode, json_schema = m.get("json_mode", False), m.get("json_schema", False)
    if type(json_mode) is not bool or type(json_schema) is not bool or anthropic and (json_mode or json_schema):
        raise ConfigError("model.json_mode and model.json_schema are booleans for OpenAI-compatible endpoints")
    temperature = (number(m["temperature"], "model.temperature", 0, 1 if anthropic else 2)
                   if "temperature" in m else None)
    effort = m.get("reasoning_effort")
    if effort is not None and (anthropic or effort not in REASONING_EFFORTS):
        raise ConfigError("model.reasoning_effort must be one of " + ", ".join(REASONING_EFFORTS) +
                          " and is only for OpenAI-compatible endpoints, OpenRouter, Cline and OpenCode Go")
    prices = []
    for name in ("input_usd_per_million", "output_usd_per_million"):
        prices.append(number(m[name], f"model.{name}", 0, 1_000_000) if name in m else None)
    if (prices[0] is None) != (prices[1] is None):
        raise ConfigError("Set both per-million prices or leave both unset")
    name = string(m.get("model"), "model.model", 180)
    if provider == "opencode-go":
        name = string(name.removeprefix("opencode-go/"), "model.model")  # OpenCode's own config writes the prefix
    return Model(identifier, provider, name, url,
                 key_env, *prices, integer(m.get("max_output_tokens", 2400), "max_output_tokens", 256, MAX_OUTPUT_TOKENS), param, json_mode, json_schema, temperature,
                 effort)


def _paths(value):
    paths = array(value, "context files", 24)
    if any(sensitive_path(p) for p in paths):
        raise ConfigError("Context paths must be safe repository-relative files and cannot be credential paths")
    return tuple(dict.fromkeys(paths))


def _excerpt(value):
    entry = obj(value, "path anchor lines applies_to", "project excerpt")
    path, = _paths([entry.get("path")])
    anchor = string(entry.get("anchor"), "excerpt.anchor", 200)
    scope = tuple(string(pattern, "excerpt path pattern", 200)
                  for pattern in array(entry.get("applies_to", []), "excerpt.applies_to", 30))
    if "\n" in anchor or "\r" in anchor or not scope:
        raise ConfigError("An excerpt needs a single-line anchor and at least one target path pattern")
    return Excerpt(path, anchor, integer(entry.get("lines"), "excerpt.lines", 1, 40), scope)


def _linked(value):
    entry = obj(value, "id repo local commit files", "linked context")
    identifier = string(entry.get("id"), "linked.id", 64)
    commit = string(entry.get("commit"), "linked.commit", 40)
    if not LABEL.fullmatch(identifier) or identifier == "project" or not SHA.fullmatch(commit):
        raise ConfigError("Linked context needs a unique id and an immutable 40-character commit SHA")
    repo, local = entry.get("repo"), entry.get("local")
    if (repo is None) == (local is None) or repo is not None and not repo_name(repo):
        raise ConfigError("A linked context needs exactly one of repo (owner/name) or local")
    paths = _paths(entry.get("files", []))
    if not paths:
        raise ConfigError("Linked context needs at least one explicitly listed file")
    return Linked(identifier, commit, paths, repo, string(local, "linked.local", 1024) if local is not None else None)


def _explore(value):
    if type(value) is bool:
        return Explore() if value else None
    obj(value, "rounds max_chars", "context.explore")
    return Explore(integer(value.get("rounds", 12), "context.explore.rounds", 1, 50),
                   integer(value.get("max_chars", 120_000), "context.explore.max_chars", 4000, 1_000_000))


def _learn(value):
    if type(value) is bool:
        return Learn() if value else None
    obj(value, "days max_items", "review.learn_from_replies")
    return Learn(integer(value.get("days", 90), "review.learn_from_replies.days", 1, 365),
                 integer(value.get("max_items", 6), "review.learn_from_replies.max_items", 1, 20))


def _large_changes(value, verifier):
    if type(value) is bool:
        return LargeChanges(second_round=verifier is not None) if value else None
    obj(value, "min_lines plan second_round", "review.large_changes")
    plan, second = value.get("plan", True), value.get("second_round", verifier is not None)
    if type(plan) is not bool or type(second) is not bool:
        raise ConfigError("review.large_changes.plan and second_round must be booleans")
    if second and verifier is None:
        raise ConfigError("review.large_changes.second_round requires review.verify_with")
    return LargeChanges(integer(value.get("min_lines", 200), "review.large_changes.min_lines", 1, 1_000_000), plan, second)


def _approval(value):
    obj(value, "min_score penalties require_addressed human_threads check_threads require_verifier", "review.approval")
    flags = {}
    for key in ("require_addressed", "human_threads", "check_threads", "require_verifier"):
        flags[key] = value.get(key, True)
        if type(flags[key]) is not bool:
            raise ConfigError(f"review.approval.{key} must be a boolean")
    penalties = dict(DEFAULT_PENALTIES)
    custom = obj(value.get("penalties", {}), " ".join(SEVERITIES), "review.approval.penalties")
    for severity, points in custom.items():
        penalties[severity] = integer(points, f"review.approval.penalties.{severity}", 0, 100)
    return Approval(min_score=integer(value.get("min_score", 80), "review.approval.min_score", 0, 100),
                    penalties=tuple((s, penalties[s]) for s in SEVERITIES), **flags)


def load_config(raw=None):
    if raw is None:
        raw = {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ConfigError(f"Invalid config JSON: {exc.msg if isinstance(exc, json.JSONDecodeError) else 'invalid value'}") from None
    obj(raw, "models primary review context workflow changelog", "config")
    review = obj(raw.get("review", {}), "categories include exclude include_pr_text language instructions rules min_severity "
                 "min_confidence max_comments chunk_chars max_diff_chars max_context_chars max_batches "
                 "max_parallel timeout structured_comments anchored_evidence verify_with verify_paths deadline max_changed_lines "
                 "skip_bots skip_label max_reviews_per_hour github_suggestions approval verify_policy "
                 "repair_findings group_files checklists large_changes learn_from_replies "
                 "verify_files skip_files compact_diff split_batches reuse_unchanged", "review")
    context = obj(raw.get("context", {}), "files linked excerpts python_files explore", "context")
    workflow = obj(raw.get("workflow", {}), "review runner publish review_mode", "workflow")
    workflow_publish = workflow.get("publish", False)
    if type(workflow_publish) is not bool:
        raise ConfigError("workflow.publish must be a boolean")
    workflow_review_mode = workflow.get("review_mode", "comment")
    if workflow_review_mode not in WORKFLOW_REVIEW_MODES:
        raise ConfigError("workflow.review_mode must be one of: " + ", ".join(WORKFLOW_REVIEW_MODES))
    workflow_review = workflow.get("review", True)
    if type(workflow_review) is not bool:
        raise ConfigError("workflow.review must be a boolean")
    workflow_runner = workflow.get("runner")
    if workflow_runner is not None and workflow_runner not in RUNNERS:
        raise ConfigError("workflow.runner must be one of: " + ", ".join(RUNNERS))
    models = tuple(_model(x) for x in array(raw.get("models", []), "models", 8))
    ids = {m.id for m in models}
    primary = raw.get("primary", models[0].id if models else None)
    if len(ids) != len(models) or (models and (not isinstance(primary, str) or primary not in ids)) or (not models and primary is not None):
        raise ConfigError("Use unique model IDs and select a configured primary model")
    structured = review.get("structured_comments", False)
    anchored = review.get("anchored_evidence", False)
    verifier = review.get("verify_with")
    include_pr_text = review.get("include_pr_text", True)
    if type(include_pr_text) is not bool:
        raise ConfigError("review.include_pr_text must be a boolean")
    if type(structured) is not bool:
        raise ConfigError("review.structured_comments must be a boolean")
    if type(anchored) is not bool or anchored and not structured:
        raise ConfigError("review.anchored_evidence must be a boolean and requires structured_comments")
    if verifier is not None:
        if not isinstance(verifier, str) or verifier not in ids:
            raise ConfigError("review.verify_with must be a configured model ID or null")
        by_id = {m.id: m for m in models}
        # A second look by the same model is only accepted when the project chooses the policy explicitly.
        if "verify_policy" not in review and by_id[primary].model.casefold() == by_id[verifier].model.casefold():
            raise ConfigError("review.verify_with must use a different model from the primary, "
                              "unless review.verify_policy is set")
    verify_policy = review.get("verify_policy", "confirm")
    if verify_policy not in VERIFY_POLICIES or "verify_policy" in review and verifier is None:
        raise ConfigError("review.verify_policy must be confirm or refute and requires review.verify_with")
    flags = {key: review.get(key, False) for key in ("repair_findings", "group_files", "checklists",
                                                     "compact_diff", "split_batches", "reuse_unchanged")}
    for key, value in flags.items():
        if type(value) is not bool:
            raise ConfigError(f"review.{key} must be a boolean")
    verify_files = review.get("verify_files", False)
    if type(verify_files) is not bool and verify_files != "repository":
        raise ConfigError('review.verify_files must be true, false, or "repository"')
    if verify_files and verifier is None:
        raise ConfigError("review.verify_files requires review.verify_with")
    skip_files = tuple(array(review.get("skip_files", []), "review.skip_files", len(SKIP_FILES)))
    if any(kind not in tuple(SKIP_FILES) for kind in skip_files) or len(set(skip_files)) != len(skip_files):
        raise ConfigError("review.skip_files must list distinct kinds: " + ", ".join(SKIP_FILES))
    categories = tuple(array(review.get("categories", list(RUBRIC)), "categories", len(RUBRIC)))
    if not categories or any(not isinstance(c, str) or c not in RUBRIC for c in categories) or len(set(categories)) != len(categories):
        raise ConfigError("Review categories must be distinct rubric keys")
    severity = review.get("min_severity", "medium")
    if severity not in SEVERITIES:
        raise ConfigError("Invalid min_severity")
    instructions = review.get("instructions", "")
    if instructions != "":
        string(instructions, "review.instructions")
    def patterns(value):
        return tuple(string(x, "path pattern", 200) for x in array(value, "path patterns", 30))
    verify_paths = patterns(review.get("verify_paths", []))
    if verify_paths and not verifier:
        raise ConfigError("review.verify_paths requires review.verify_with")
    suggestions = review.get("github_suggestions", False)
    if type(suggestions) is not bool or (suggestions and not verifier):
        raise ConfigError("review.github_suggestions must be a boolean and requires review.verify_with when enabled")
    rules = []
    for rule in array(review.get("rules", []), "rules", 10):
        obj(rule, "paths instructions", "path rule")
        paths = patterns(rule.get("paths"))
        if not paths:
            raise ConfigError("A path rule needs at least one pattern")
        rules.append((paths, string(rule.get("instructions"), "rule.instructions", 1500)))
    linked = tuple(_linked(x) for x in array(context.get("linked", []), "linked repos", 8))
    files = _paths(context.get("files", []))
    python_files = _paths(array(context.get("python_files", []), "context.python_files", 12))
    if any(not path.endswith(".py") or "*" in path or "?" in path for path in python_files):
        raise ConfigError("context.python_files requires literal .py paths")
    excerpts = tuple(_excerpt(x) for x in array(context.get("excerpts", []), "project excerpts", 24))
    if (len({x.id for x in linked}) != len(linked) or
            len(files) + len(excerpts) + len(python_files) + sum(len(x.files) for x in linked) > 48):
        raise ConfigError("Use unique linked IDs and at most 48 context entries")
    def bounded(key, default, low, high):
        return integer(review.get(key, default), key, low, high)
    skip_bots = review.get("skip_bots", False)
    if type(skip_bots) is not bool:
        raise ConfigError("review.skip_bots must be a boolean")
    skip_label = review.get("skip_label", "")
    if skip_label != "":
        string(skip_label, "review.skip_label", 50)
    approval = _approval(review["approval"]) if "approval" in review else None
    chunk = bounded("chunk_chars", 14000, 256, 50000)
    budget = bounded("max_diff_chars", 80000, chunk, 500000)
    return Config(models=models, primary=primary, categories=categories,
                  include=patterns(review.get("include", [])), exclude=patterns(review.get("exclude", [])),
                  include_pr_text=include_pr_text,
                  language=string(review.get("language", "English"), "language", 48),
                  instructions=instructions, rules=tuple(rules), min_severity=severity,
                  min_confidence=number(review.get("min_confidence", .7), "min_confidence", 0, 1),
                  max_comments=bounded("max_comments", 12, 0, 30), structured_comments=structured,
                  anchored_evidence=anchored, github_suggestions=suggestions,
                  verify_with=verifier, verify_paths=verify_paths, chunk_chars=chunk, max_diff_chars=budget,
                  max_context_chars=bounded("max_context_chars", 8000, 0, 30000),
                  max_batches=bounded("max_batches", 12, 1, 32),
                  max_parallel=bounded("max_parallel", 4, 1, 8),
                  timeout=bounded("timeout", 75, 5, 300), deadline=bounded("deadline", 0, 0, 1800),
                  max_changed_lines=bounded("max_changed_lines", 0, 0, 1_000_000), skip_bots=skip_bots,
                  skip_label=skip_label, max_reviews_per_hour=bounded("max_reviews_per_hour", 0, 0, 100),
                  files=files, linked=linked, excerpts=excerpts, python_files=python_files,
                  explore=_explore(context.get("explore", False)), verify_policy=verify_policy, verify_files=verify_files, **flags,
                  large_changes=_large_changes(review.get("large_changes", False), verifier),
                  workflow_review=workflow_review, workflow_runner=workflow_runner,
                  workflow_publish=workflow_publish, workflow_review_mode=workflow_review_mode, approval=approval,
                  learn=_learn(review.get("learn_from_replies", False)), skip_files=skip_files)
