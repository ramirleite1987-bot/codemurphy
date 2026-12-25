"""Opt-in PostHog telemetry about review runs: counts, timings, tokens and costs, never code.

Nothing is sent unless CODEMURPHY_POSTHOG_KEY holds a PostHog project API key. Events carry only
numbers, model identifiers, the repository name and PR number; no paths, diff lines, prompts, PR
text, finding titles or evidence ever leave the runner through this module. A telemetry failure
never changes the review result or the exit code.
"""
from datetime import datetime, timezone
import os
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from . import __version__
from .config import SEVERITIES
from .http import RequestError, json_request
from .redact import redact

KEY_ENV = "CODEMURPHY_POSTHOG_KEY"
HOST_ENV = "CODEMURPHY_POSTHOG_HOST"
SWITCH_ENV = "CODEMURPHY_TELEMETRY"
DEFAULT_HOST = "https://us.i.posthog.com"
REVIEW_EVENT = "codemurphy review"
MODEL_EVENT = "codemurphy model run"
SKIPPED_EVENT = "codemurphy review skipped"
ERROR_EVENT = "codemurphy review error"
_LOCAL = ("127.0.0.1", "::1", "localhost")
_TIMEOUT = 5


def settings(environ=None):
    """Return (endpoint, key) when telemetry is enabled, otherwise None."""
    env = os.environ if environ is None else environ
    key = (env.get(KEY_ENV) or "").strip()
    if not key or (env.get(SWITCH_ENV) or "").strip().lower() in ("0", "false", "off", "no"):
        return None
    host = (env.get(HOST_ENV) or "").strip() or DEFAULT_HOST
    parts = urlsplit(host)
    secure = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOCAL)
    if not secure or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        return None
    return host.rstrip("/") + "/batch/", key


def _sum(values):
    values = list(values)
    if not values or any(v is None for v in values):
        return None
    return round(sum(values), 10)


def _publication(value):
    if not value:
        return "none"
    word = str(value).split()[0].split("(")[0]
    return word if word in ("posted", "already-posted", "withheld", "skipped", "failed") else "other"


def _outcome(code):
    return {0: "ok", 1: "findings_gate", 2: "incomplete"}.get(code, "error")


def _github_env(env):
    fields = {"github_run_id": "GITHUB_RUN_ID", "github_run_attempt": "GITHUB_RUN_ATTEMPT",
              "github_event_name": "GITHUB_EVENT_NAME", "runner_os": "RUNNER_OS"}
    return {name: env[var] for name, var in fields.items() if env.get(var)}


def _base(report, command, env):
    source = report.get("source") or {}
    repo = source.get("repo") or ""
    props = {"$process_person_profile": False, "$lib": "codemurphy", "codemurphy_version": __version__,
             "command": command, "source_kind": source.get("kind") or command,
             "repo": redact(str(repo)) if source.get("kind") == "github" else None,
             "pr": source.get("pr"), "run_id": report.get("run_id"), **_github_env(env)}
    return props, (f"repo:{props['repo']}" if props["repo"] else "codemurphy:local")


def _reviewers(report):
    """Yield (label, role, stats) for each model that ran, including the verifier."""
    primary = report.get("primary")
    for label, stats in (report.get("models") or {}).items():
        yield label, "primary" if label == primary else "shadow", stats
    if verification := report.get("verification"):
        yield f"verify:{verification.get('reviewer')}", "verifier", verification


def _event(name, distinct_id, properties, now, salt):
    seed = f"codemurphy:{properties.get('run_id') or salt}:{name}:{salt}"
    return {"event": name, "distinct_id": distinct_id, "timestamp": now,
            "uuid": str(uuid5(NAMESPACE_URL, seed)), "properties": properties}


def review_events(report, *, command, exit_code, duration_ms, environ=None, now=None):
    """Translate a review report into PostHog events, keeping only aggregate numbers."""
    env = os.environ if environ is None else environ
    now = now or datetime.now(timezone.utc).isoformat()
    base, distinct_id = _base(report, command, env)
    if report.get("skipped"):
        return [_event(SKIPPED_EVENT, distinct_id, {**base, "reason": redact(str(report["skipped"]))[:120],
                                                     "review_mode": report.get("review_mode"),
                                                     "duration_ms": duration_ms}, now, "skip")]
    reviewers = list(_reviewers(report))
    coverage = report.get("coverage") or {}
    findings = report.get("findings") or []
    severities = {f"findings_{level}": sum(1 for f in findings if f.get("severity") == level)
                  for level in SEVERITIES}
    verification = report.get("verification") or {}
    incremental = report.get("incremental") or {}
    primary_stats = (report.get("models") or {}).get(report.get("primary")) or {}
    props = {
        **base,
        "mode": report.get("mode"), "review_mode": report.get("review_mode"),
        "primary_model": primary_stats.get("model"), "primary_provider": primary_stats.get("provider"),
        "prompt_version": report.get("prompt_version"), "language": report.get("language"),
        "config_sha256": (report.get("config_sha256") or "")[:12] or None,
        "exit_code": exit_code, "outcome": _outcome(exit_code),
        "duration_ms": duration_ms, "review_wall_ms": report.get("wall_ms"),
        "files": coverage.get("files"), "excluded_files": coverage.get("excluded_files"),
        "eligible_lines": coverage.get("eligible_lines"), "reviewed_lines": coverage.get("reviewed_lines"),
        "omitted_lines": coverage.get("omitted_lines"), "batches": coverage.get("batches"),
        "skipped_files": sum((coverage.get("skipped_files") or {}).values()),
        "skipped_lines": coverage.get("skipped_lines", 0),
        "reused_files": coverage.get("reused_files", 0), "reused_lines": coverage.get("reused_lines", 0),
        "coverage_partial": bool(coverage.get("partial")),
        "models_count": len(report.get("models") or {}),
        "requests": _sum(s.get("requests", 0) for _, _, s in reviewers) or 0,
        "failed_requests": _sum(s.get("failed_requests", 0) for _, _, s in reviewers) or 0,
        "input_tokens": _sum(s.get("input_tokens") for _, _, s in reviewers),
        "output_tokens": _sum(s.get("output_tokens") for _, _, s in reviewers),
        "estimated_usd": _sum(s.get("estimated_usd") for _, _, s in reviewers),
        "billed_usd": _sum(s.get("billed_usd") for _, _, s in reviewers),
        "findings_total": len(findings), **severities,
        "static_findings": len((report.get("candidates") or {}).get("static") or []),
        "verification_enabled": bool(verification),
        "verification_checked": verification.get("checked"), "verification_confirmed": verification.get("confirmed"),
        "incremental_mode": incremental.get("mode") or "off",
        "incremental_files": incremental.get("files"), "incremental_unchanged_files": incremental.get("unchanged_files"),
        "publication": _publication(report.get("publication")),
        "review_verdict": {"posted (APPROVE)": "APPROVE", "posted (REQUEST_CHANGES)": "REQUEST_CHANGES"}.get(
            report.get("publication")) if report.get("review_mode") == "approve-reject" else None,
        "context_available": report.get("context_available"), "context_used": report.get("context_used"),
        "warnings_count": len(report.get("warnings") or []),
    }
    if not reviewers:
        for field in ("input_tokens", "output_tokens", "estimated_usd", "billed_usd"):
            props[field] = 0
    events = [_event(REVIEW_EVENT, distinct_id, props, now, "review")]
    for label, role, stats in reviewers:
        latencies = stats.get("latencies_ms") or []
        events.append(_event(MODEL_EVENT, distinct_id, {
            **base, "reviewer": redact(str(label)), "role": role, "mode": report.get("mode"),
            "provider": stats.get("provider"), "model": stats.get("model"),
            "resolved_models": stats.get("resolved_models") or [],
            "tool_calls": sum(((stats.get("exploration") or {}).get("tool_calls") or {}).values()),
            "requests": stats.get("requests"), "failed_requests": stats.get("failed_requests"),
            "extra_requests": stats.get("extra_requests", 0), "split_batches": stats.get("split_batches", 0),
            "repeated_requests": stats.get("repeated_requests", 0),
            "findings": stats.get("findings"), "rejected": stats.get("rejected"), "filtered": stats.get("filtered"),
            "input_tokens": stats.get("input_tokens"), "output_tokens": stats.get("output_tokens"),
            "estimated_usd": stats.get("estimated_usd"), "billed_usd": stats.get("billed_usd"),
            "p95_latency_ms": stats.get("p95_latency_ms"), "max_latency_ms": max(latencies) if latencies else None,
            "wall_ms": stats.get("wall_ms"),
            "errors": [redact(str(e))[:120] for e in (stats.get("errors") or [])][:5],
        }, now, f"model:{label}"))
    return events


def error_events(error, *, command, duration_ms, environ=None, now=None):
    """A failed run reports only the exception type, never its message."""
    env = os.environ if environ is None else environ
    now = now or datetime.now(timezone.utc).isoformat()
    props = {"$process_person_profile": False, "$lib": "codemurphy", "codemurphy_version": __version__,
             "command": command, "error_type": type(error).__name__, "exit_code": 2,
             "duration_ms": duration_ms, **_github_env(env)}
    repo = env.get("GITHUB_REPOSITORY")
    if repo:
        props["repo"] = redact(repo)
    salt = f"{env.get('GITHUB_RUN_ID', '')}:{env.get('GITHUB_RUN_ATTEMPT', '')}:{now}"
    return [_event(ERROR_EVENT, f"repo:{props['repo']}" if repo else "codemurphy:local", props, now, salt)]


def send(events, *, environ=None, request=None):
    """Deliver events when telemetry is enabled. Returns True only on a confirmed delivery."""
    target = settings(environ)
    if not target or not events:
        return False
    url, key = target
    request = request or json_request
    try:
        request(url, method="POST", headers={"Content-Type": "application/json", "User-Agent": "codemurphy"},
                body={"api_key": key, "batch": events}, timeout=_TIMEOUT, limit=64_000)
    except (RequestError, OSError, ValueError, TypeError):
        return False
    return True
