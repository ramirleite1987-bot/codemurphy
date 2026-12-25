"""Command-line entry point for local review, GitHub delivery, and evaluation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from . import __version__
from . import approval as approval_gate
from . import lessons, reuse
from .benchmark import BenchmarkError, evaluate, load_suite, read_json
from .config import BASE_CONFIG_KEY_ENVS, ConfigError, SEVERITIES, SHA, load_config, repo_name
from .context import local_refs
from .dependencies import DependencyError, add_command as add_dependency_command
from .diff import eligible_changes, from_unified, reviewable
from .github import (REVIEW_MODES, GitHub, GitHubError, PublicationWithheld, PullFiles, Skipped, already_reviewed,
                     can_write, changed_since, clear_notice, finding_fingerprint, github_refs, last_reviewed_head,
                     own_texts, post_notice, publish, recent_comments, review_publisher, reviews_since, scope_to,
                     snapshot)
from .explore import Repository, github_repository
from .gitlocal import GitError, blob_at, root_of, snapshot as git_snapshot
from .history import VERDICTS, calibrate, feedback, metrics, record
from .redact import redact
from .render import markdown, notice_reasons, plain
from .review import publication_findings, run_review
from . import telemetry
from .posthog_dashboard import add_command as add_posthog_command
from .panel import add_command as add_panel_command
from .changelog import add_command as add_changelog_command

_CONFIG_LIMIT = 128_000


def _write(value, output=None):
    if output:
        Path(output).write_text(value, encoding="utf-8")
    else:
        sys.stdout.write(value)


def _json(value):
    return json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def _emit(report, args):
    args.telemetry_report = report
    if args.db and not report.get("skipped"):
        record(args.db, report)
    _write(_json(report) if args.format == "json" else markdown(report), args.output)
    if getattr(args, "summary", None):
        with Path(args.summary).open("a", encoding="utf-8") as file:
            file.write(markdown(report, summary=True))


def _requires_models(config, args):
    if not config.models and not args.static_only:
        raise ConfigError("No models configured; set up a trusted config or use --static-only")


def _missing_keys(config, mode):
    """Credential variables the models of this run need but the caller left empty."""
    ids = {m.id for m in config.models} if mode == "compare" else {config.primary, config.verify_with}
    return sorted({m.api_key_env for m in config.models
                   if m.id in ids and m.api_key_env and not (os.getenv(m.api_key_env) or "").strip()})


def _warn(message):
    if os.getenv("GITHUB_ACTIONS") == "true":
        print(f"::warning title=CodeMurphy::{message}", file=sys.stderr)


def _review_token():
    return (os.getenv("CODEMURPHY_GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN") or
            os.getenv("GH_TOKEN"))


def _status(report, threshold, model_ids, findings):
    if (report["coverage"]["partial"] or any(report["models"][m]["failed_requests"] for m in model_ids) or
            (not findings and (report.get("verification") or {}).get("unresolved_ids")) or
            (report.get("verification") or {}).get("failed_requests", 0)):
        return 2
    if threshold and any(SEVERITIES.index(f["severity"]) >= SEVERITIES.index(threshold) for f in findings):
        return 1
    return 0


def _local(args):
    root = root_of(args.repo)
    if args.staged and args.head != "HEAD":
        raise ConfigError("--head cannot be used with --staged")
    base, head, raw = git_snapshot(root, args.base, args.head, args.staged)
    if args.config:
        config = load_config(read_json(args.config, _CONFIG_LIMIT))
    elif args.use_base_config:
        config = load_config(blob_at(root, base, ".codemurphy.json", limit=_CONFIG_LIMIT).decode("utf-8"))
    else:
        config = load_config()
    _requires_models(config, args)
    files = from_unified(raw)
    refs, warnings = ((), ()) if args.static_only else local_refs(
        config, root, base, remote=GitHub(os.getenv("CODEMURPHY_CONTEXT_TOKEN") or _review_token()), files=files)
    report = run_review(config, files, refs, mode=args.mode, static_only=args.static_only,
                        source={"kind": "git", "repo": redact(root.name), "base": base, "head": head,
                                "staged": args.staged}, warnings=warnings,
                        repository=Repository(root, head, files, config, root.name)
                        if (config.explore or config.verify_files) and not args.static_only else None)
    _emit(report, args)
    return _status(report, args.fail_on, report["models"], report["findings"])


def _github(args):
    formal = args.review_mode == "approve-reject"
    if args.only_findings and not args.publish:
        raise ConfigError("--only-findings requires --publish")
    if args.only_findings and formal:
        raise ConfigError("--only-findings is available only in comment review mode")
    if args.publish and formal and args.publish_scope != "primary":
        raise ConfigError("Approve/reject publication requires --publish-scope primary")
    if args.incremental and not (args.publish and not formal and not args.fail_on):
        raise ConfigError("--incremental requires --publish in comment mode without --fail-on")
    if args.use_base_config and not args.trusted_base:
        raise ConfigError("--use-base-config on GitHub requires --trusted-base BRANCH")
    if not (args.static_only or args.config or args.use_base_config):
        raise ConfigError("Select a trusted local --config or explicitly opt in to --use-base-config")
    token = _review_token()
    if args.publish and not token:
        raise ConfigError("Publishing requires CODEMURPHY_GITHUB_TOKEN, GITHUB_TOKEN, or GH_TOKEN")
    for field, value in (("--expected-head", args.expected_head), ("--expected-base", args.expected_base)):
        if value is not None and not SHA.fullmatch(value):
            raise ConfigError(f"{field} must be a commit SHA")
    api = GitHub(token)
    try:
        pr = snapshot(api, args.repo, args.pr, expected_head=args.expected_head,
                      expected_base=args.expected_base, trusted_base=args.trusted_base, allow_forks=args.allow_forks,
                      pinned_diff=formal)
    except Skipped as exc:
        _emit({"schema": 1, "skipped": str(exc), "review_mode": args.review_mode}, args)
        return 0
    publisher = args.publisher_login
    if args.publish and not formal:
        publisher = review_publisher(api, publisher)
        if not args.fail_on and already_reviewed(api, pr, publisher):
            _emit({"schema": 1, "skipped": "This publisher already reviewed the exact base and head",
                   "review_mode": args.review_mode}, args)
            return 0
    scope, review_files = None, pr.files
    if args.incremental:
        since = last_reviewed_head(api, pr, publisher)
        paths = None if since is None else changed_since(api, pr, since)
        if since is None:
            scope = {"mode": "full", "since": None, "reason": "no earlier CodeMurphy review"}
        elif paths is None:
            scope = {"mode": "full", "since": since, "reason": "the reviewed commit is not an ancestor of the head"}
        else:
            scoped = scope_to(pr, paths)
            if not scoped.files:
                _emit({"schema": 1, "skipped": f"No PR files changed since the review of {since[:12]}",
                       "review_mode": args.review_mode}, args)
                return 0
            scope = {"mode": "delta", "since": since, "files": len(scoped.files),
                     "unchanged_files": len(pr.files) - len(scoped.files)}
            review_files = scoped.files
    if args.config:
        config = load_config(read_json(args.config, _CONFIG_LIMIT))
    elif args.use_base_config:
        try:
            raw = api.blob(pr.repo, pr.base, args.config_path, limit=_CONFIG_LIMIT)
        except GitHubError as exc:
            if exc.status != 404 or not args.static_only:
                raise
            raw = b"{}"
        config = load_config(raw.decode("utf-8"))
        if not args.static_only and any(model.api_key_env not in BASE_CONFIG_KEY_ENVS for model in config.models):
            raise ConfigError("Base-branch config must use a supported model credential environment variable")
    else:
        config = load_config()
    _requires_models(config, args)
    if (formal and args.publish and not args.static_only and config.same_model_verifier() and
            (config.approval is None or config.approval.require_verifier)):
        raise ConfigError("approve-reject needs a different model in review.verify_with, "
                          "or review.approval.require_verifier false")
    def skip(reason):
        _emit({"schema": 1, "skipped": reason, "review_mode": args.review_mode}, args)
        return 0
    if not args.static_only:
        if not config.workflow_review:
            return skip("The model review is turned off in the CodeMurphy settings (workflow.review)")
        missing = _missing_keys(config, args.mode)
        if missing:
            reason = (f"The {', '.join(missing)} secret is empty, so the model review was skipped. "
                      "Add it in Settings > Secrets and variables > Actions")
            _warn(reason)
            return skip(reason)
    if config.skip_bots and pr.author_is_bot:
        return skip("The PR was opened by a bot account and review.skip_bots is on")
    if config.skip_label and any(x.casefold() == config.skip_label.casefold() for x in pr.labels):
        return skip(f"The PR carries the {config.skip_label} label")
    if config.max_reviews_per_hour and args.publish and publisher:
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if reviews_since(api, pr, publisher, since) >= config.max_reviews_per_hour:
            reason = f"This PR already had {config.max_reviews_per_hour} review(s) in the last hour"
            _notify(api, pr, [reason], config, publisher)
            return skip(reason)
    static_only = args.static_only
    limited = None
    changed_lines = eligible_changes(pr.files, config)
    if config.max_changed_lines and changed_lines > config.max_changed_lines and not static_only:
        # A very large PR gets the fast deterministic check; the models would mostly hit their budgets.
        static_only = True
        limited = {"changed_lines": changed_lines, "max_changed_lines": config.max_changed_lines}
    if args.publish and not static_only and config.verify_with and args.publish_scope != "primary":
        raise ConfigError("Verified publication requires --publish-scope primary; compare mode still reports shadow models")
    # With nothing for the models to read, there is no point in fetching what goes with it.
    reading = not static_only and bool(reviewable(review_files, config)[0])
    refs, warnings, answered = (), (), ()
    memory = kept = reused = None
    if reading:
        remember = config.reuse_unchanged and args.publish and args.mode == "primary" and not args.incremental
        # These do not depend on each other: together they take as long as the slowest one.
        with ThreadPoolExecutor(max_workers=3) as pool:
            context = pool.submit(github_refs, api, GitHub(os.getenv("CODEMURPHY_CONTEXT_TOKEN") or token), pr, config,
                                  files=review_files)
            replies = pool.submit(_replies, api, pr, config, publisher) if config.learn else None
            texts = pool.submit(lambda: own_texts(api, pr, review_publisher(api, publisher))) if remember else None
        refs, warnings = context.result()
        if args.publish and any(r.private for r in refs):
            raise GitHubError("Private linked context requires report-only mode")
        if replies:
            answered, problems = replies.result()
            warnings = [*warnings, *problems]
        if texts:
            key = next(m.api_key_env for m in config.models if m.id == config.primary)
            try:
                memory = reuse.Memory(os.getenv(key or ""), pr.repo, pr.number, config, refs, formal=formal)
            except ValueError as exc:
                warnings = [*warnings, f"{exc}; every file was reviewed"]
            else:
                kept, reused = _keep(texts.result, pr, config, memory)
    with ExitStack() as cleanup:
        def fetch(**options):
            return cleanup.enter_context(github_repository(pr.repo, pr.head, pr.files, config, token, **options))
        repository = None
        if config.explore and reading:
            try:
                repository = fetch()
            except (GitError, OSError):
                warnings = [*warnings, "The repository could not be fetched, so the review saw only the diff and the "
                                       "configured context"]
        if repository is None and config.verify_files and reading:
            # A finding that needs the rest of the repository has it fetched then: most reviews have no finding.
            search = config.verify_files == "repository" and not config.explore
            repository = PullFiles(api, pr, config, partial(fetch, to_search=True) if search else None)
        report = run_review(config, review_files, refs, mode=args.mode, static_only=static_only, formal=formal,
                            pr_text=pr.text, source={"kind": "github", "repo": pr.repo, "pr": pr.number,
                                                     "base": pr.base, "head": pr.head},
                            warnings=warnings, repository=repository, answered=answered, kept=kept)
    if isinstance(repository, PullFiles) and (problems := repository.problems()):
        report["warnings"].append(f"The verifier could not read every file with a finding: {'; '.join(problems)}")
    report["review_mode"] = args.review_mode
    if scope is not None:
        report["incremental"] = scope
    if limited is not None:
        report["limited"] = limited
    state = None
    if memory:
        report["reuse"] = reused
        state = memory.write(pr.head, reviewable(pr.files, config)[0], report["clean_files"], time.time())
    if pr.diff_base is not None:
        report["source"]["diff_base"] = pr.diff_base
    if config.approval is not None:
        _score(api, pr, report, config, args, publisher, not reading)
    primary = args.publish_scope == "primary" and args.publish
    ids = [config.primary] if primary and not static_only else list(report["models"])
    findings = publication_findings(report, args.publish_scope) if args.publish else report["findings"]
    code = _status(report, args.fail_on, ids, findings)
    if args.publish:
        withheld = None
        if not formal and code == 2:
            report["publication"] = "withheld because review coverage was incomplete"
            withheld = "The review was incomplete"
        elif args.only_findings and (not findings or not config.max_comments):
            report["publication"] = "skipped because there are no publishable findings"
        else:
            try:
                report["publication"] = publish(api, pr, report, config, publisher=publisher,
                                                scope=args.publish_scope, review_mode=args.review_mode,
                                                skip_empty=args.only_findings, state=state)
            except PublicationWithheld as exc:
                code = 2
                report["publication"] = f"withheld: {exc}"
                withheld = str(exc)
            except GitHubError as exc:
                code = 2
                report["publication"] = "failed"
                report["warnings"].append(str(exc))
        if withheld and not (pr.target is not None and pr.target.draft):
            warning = _notify(api, pr, notice_reasons(report, config.language, fallback=withheld), config, publisher,
                              findings=len(findings), state=state)
        elif report["publication"].startswith(("posted", "already-posted")):
            warning = _notify(api, pr, None, config, publisher)
        else:
            warning = None
        if warning:
            report["warnings"].append(warning)
    _emit(report, args)
    return code


def _run_url():
    server, repo, run = (os.getenv(key, "") for key in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    if server == "https://github.com" and repo_name(repo) and run.isascii() and run.isdigit():
        return f"{server}/{repo}/actions/runs/{run}"
    return None


def _replies(api, pr, config, publisher):
    """The earlier findings a maintainer answered (review.learn_from_replies), and why they could not be read."""
    try:
        if not publisher:
            raise GitHubError("--publisher-login is required to tell which findings are its own")
        return lessons.learn(recent_comments(api, pr.repo, config.learn.days), publisher,
                             lambda login: can_write(api, pr.repo, login)), ()
    except (GitHubError, AttributeError, KeyError, TypeError) as exc:
        detail = str(exc) if isinstance(exc, GitHubError) else "unexpected GitHub response"
        return (), (f"Replies to earlier findings unavailable: {detail}",)


def _keep(texts, pr, config, memory):
    """The paths whose earlier result stands (review.reuse_unchanged), and what the report says about them.

    `texts()` gives what the publisher already wrote on the PR, where that result is, or raises.
    """
    try:
        earlier = memory.read(texts())
    except (GitHubError, AttributeError, KeyError, TypeError) as exc:
        detail = str(exc) if isinstance(exc, GitHubError) else "unexpected GitHub response"
        return frozenset(), {"since": None, "reason": f"the earlier result could not be read: {detail}"}
    kept, reason = memory.keep(reviewable(pr.files, config)[0], earlier)
    return kept, {"since": earlier.head if earlier else None, "reason": reason}


def _notify(api, pr, reasons, config, publisher, *, findings=0, state=None):
    """Tell the PR that a commit got no review, or with `reasons` None that it now has one. Never changes the result."""
    try:
        if reasons is None:
            clear_notice(api, pr, publisher=publisher, language=config.language)
        else:
            post_notice(api, pr, reasons, publisher=publisher, language=config.language, run_url=_run_url(),
                        findings=findings, state=state)
    except (GitHubError, AttributeError, KeyError, TypeError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, GitHubError) else "unexpected GitHub response"
        return f"The notice on the PR could not be updated: {detail}"
    return None


def _score(api, pr, report, config, args, publisher, no_model):
    """Attach the score-based verdict (review.approval) to the report, in report-only runs too."""
    policy = config.approval
    findings = publication_findings(report, args.publish_scope)
    current = {finding_fingerprint(issue, pr.files) for issue in findings}
    rows, checked = [], True
    if policy.require_addressed:
        try:
            threads = approval_gate.fetch_threads(api, pr.repo, pr.number)
        except (GitHubError, ValueError) as exc:
            checked = False
            report["warnings"].append(f"Earlier review threads unavailable: {exc}")
        else:
            rows = approval_gate.classify(threads, publisher=publisher or "codemurphy[bot]", pr_author=pr.author,
                                          current=current, policy=policy)
            if policy.check_threads and not no_model and config.primary:
                model = next(m for m in config.models if m.id == config.primary)
                report["warnings"].extend(approval_gate.judge(rows, pr.files, model, config))
    report["approval"] = approval_gate.decide(findings, rows, policy, threads_checked=checked)


def _bench_markdown(result):
    def pct(number):
        return "—" if number is None else f"{number:.1%}"

    def usd(number):
        return "—" if number is None else f"{number:.6f}"

    shared = result["common_cases"]
    total = result["case_count"]
    # Every reviewer is scored against the same labels, including the static check.
    cases = result["candidates"]["static"]["cases"]
    clean = sum(cases[key]["expected_weight"] == 0 for key in shared)
    lines = [f"## Benchmark: {plain(result['suite'])}", "",
             f"Common completed cases: {len(shared)}/{total}.",
             f"Suite SHA-256: `{result['suite_sha256']}`", ""]
    if not shared:
        lines.extend(["No common completed cases. Only completion counts are comparable.", "",
                      "| Reviewer | Completed |", "| --- | ---: |"])
    else:
        lines.extend(["| Reviewer | Completed | TP/FP/FN | Clean flagged | Precision | Recall | "
                      "Weighted recall | Billed USD | Est. USD | p95 (timed) |",
                      "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
    for label, candidate in result["candidates"].items():
        name = "**published-primary**" if result["models"] and label == "published-primary" else plain(label)
        row = f"| {name} | {candidate['completed_cases']}/{total} |"
        if not shared:
            lines.append(row)
            continue
        common = candidate["common"]
        flagged = f"{common['clean_cases_with_findings']}/{clean}" if clean else "—"
        weighted = pct(common["weighted_recall"])
        if common["expected_weight"]:
            weighted += f" ({common['matched_weight']}/{common['expected_weight']})"
        timed = common["measured_latency_cases"]
        latency = f"{common['p95_latency_ms']:.0f} ms" if timed == len(shared) else "—"
        lines.append(f"{row} {common['tp']}/{common['fp']}/{common['fn']} | {flagged} | "
                     f"{pct(common['precision'])} | {pct(common['recall'])} | {weighted} | "
                     f"{usd(common['billed_usd'])} | {usd(common['cost_usd'])} | "
                     f"{latency} ({timed}/{len(shared)}) |")
    return "\n".join(lines) + "\n"


def _bench(args):
    repository = root_of(args.repository) if args.repository else None
    suite = load_suite(args.suite, repository)
    if args.describe:
        _write(_json({"suite": suite.id, "suite_sha256": suite.sha256, "cases": [x.id for x in suite.cases]}),
               args.output)
        return 0
    config = load_config(read_json(args.config, _CONFIG_LIMIT)) if args.config else load_config()
    _requires_models(config, args)
    baselines = {}
    for entry in args.baseline:
        label, sep, file = entry.partition("=")
        if not sep or not file or label in baselines:
            raise BenchmarkError("Use --baseline LABEL=FILE with a unique label")
        baselines[label] = read_json(file)
    result = evaluate(suite, config, static_only=args.static_only, baselines=baselines, repository=repository)
    _write(_json(result) if args.format == "json" else _bench_markdown(result), args.output)
    return 0 if len(result["common_cases"]) == result["case_count"] else 2


def _calibrate(args):
    config = load_config(read_json(args.config, _CONFIG_LIMIT))
    _write(_json(calibrate(args.db, args.repo, config)))
    return 0


def _review_args(parser):
    parser.add_argument("--mode", choices=("primary", "compare"), default="primary",
                        help="Use the primary reviewer or run all models on the same inputs")
    parser.add_argument("--static-only", action="store_true", help="Skip model calls and linked context")
    parser.add_argument("--fail-on", choices=SEVERITIES, help="Exit 1 for findings at this severity or higher")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--output", help="Write the report to this file")
    parser.add_argument("--db", help="Record telemetry and finding IDs in this SQLite database")


def build_parser():
    parser = argparse.ArgumentParser(prog="codemurphy", description="Evidence-based review and model benchmarking")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    local = sub.add_parser("review", help="Review a Git commit range or the index")
    local.add_argument("--repo", default=".")
    range_args = local.add_mutually_exclusive_group(required=True)
    range_args.add_argument("--base", help="Base ref; compare from the merge base to --head")
    range_args.add_argument("--staged", action="store_true", help="Review the index against HEAD")
    local.add_argument("--head", default="HEAD")
    local_cfg = local.add_mutually_exclusive_group()
    local_cfg.add_argument("--config", help="Explicit trusted config")
    local_cfg.add_argument("--use-base-config", action="store_true",
                           help="Trust .codemurphy.json at the Git base commit")
    _review_args(local)
    local.set_defaults(handler=_local)

    remote = sub.add_parser("github", help="Read a GitHub PR; optionally publish an inline review")
    remote.add_argument("--repo", required=True)
    remote.add_argument("--pr", required=True, type=int)
    remote.add_argument("--expected-head")
    remote.add_argument("--expected-base")
    remote.add_argument("--trusted-base")
    remote.add_argument("--allow-forks", action="store_true")
    remote_cfg = remote.add_mutually_exclusive_group()
    remote_cfg.add_argument("--config", help="Explicit trusted local config")
    remote_cfg.add_argument("--use-base-config", action="store_true",
                            help="Trust remote configuration at --trusted-base")
    remote.add_argument("--config-path", default=".codemurphy.json", help="Path at the PR base commit")
    remote.add_argument("--publish", action="store_true", help="Submit the selected GitHub review")
    remote.add_argument("--review-mode", choices=REVIEW_MODES, default="comment",
                        help="Comment or submit an approval/request for changes after a complete verified review")
    remote.add_argument("--only-findings", action="store_true",
                        help="In comment mode, skip the GitHub review when there are no publishable findings")
    remote.add_argument("--publish-scope", choices=("primary", "combined"), default="primary")
    remote.add_argument("--incremental", action="store_true",
                        help="In comment mode, review only PR files changed since this publisher's last review")
    remote.add_argument("--publisher-login", help="Bot identity for review deduplication; defaults to GET /user")
    remote.add_argument("--summary", help="Append a redacted summary to this file")
    _review_args(remote)
    remote.set_defaults(handler=_github)

    add_dependency_command(sub)
    add_posthog_command(sub)
    add_panel_command(sub)
    add_changelog_command(sub)

    bench = sub.add_parser("benchmark", help="Score model and imported findings on a labeled suite")
    bench.add_argument("suite")
    bench.add_argument("--config", help="Trusted review/model config; context comes from suite snapshots")
    bench.add_argument("--repository", help="Local clone with the commits of cases that use base and head")
    bench.add_argument("--static-only", action="store_true")
    bench.add_argument("--baseline", action="append", default=[], metavar="LABEL=FILE")
    bench.add_argument("--describe", action="store_true", help="Print the case IDs and suite hash without reviewing")
    bench.add_argument("--format", choices=("markdown", "json"), default="markdown")
    bench.add_argument("--output")
    bench.set_defaults(handler=_bench)

    add = sub.add_parser("record", help="Import a saved JSON review into history")
    add.add_argument("report")
    add.add_argument("--db", required=True)
    add.set_defaults(handler=lambda a: record(a.db, read_json(a.report, 32_000_000)) or 0)
    vote = sub.add_parser("feedback", help="Rate a previously recorded finding")
    vote.add_argument("--db", required=True)
    vote.add_argument("--run", required=True)
    vote.add_argument("--finding", required=True)
    vote.add_argument("--verdict", choices=VERDICTS, required=True)
    vote.set_defaults(handler=lambda a: feedback(a.db, a.run, a.finding, a.verdict) or 0)
    history = sub.add_parser("metrics", help="Aggregate model usage and rated findings")
    history.add_argument("--db", required=True)
    history.add_argument("--repo", help="Filter by the repository shown in the review report")
    history.set_defaults(handler=lambda a: _write(_json(metrics(a.db, a.repo))) or 0)
    calibration = sub.add_parser("calibrate", help="Suggest a confidence threshold from project feedback offline")
    calibration.add_argument("--db", required=True)
    calibration.add_argument("--repo", required=True, help="Exact repository name from the review report")
    calibration.add_argument("--config", required=True, help="Review configuration to evaluate without modifying it")
    calibration.set_defaults(handler=_calibrate)
    return parser


_TELEMETRY_COMMANDS = ("review", "github")


def _report_telemetry(args, started, code=None, error=None):
    """Opt-in PostHog delivery of run metrics; it never changes the exit code."""
    if args.command not in _TELEMETRY_COMMANDS or not telemetry.settings():
        return
    duration = round((time.perf_counter() - started) * 1000, 1)
    report = getattr(args, "telemetry_report", None)
    if report is not None:
        events = telemetry.review_events(report, command=args.command, exit_code=code, duration_ms=duration)
    elif error is not None:
        events = telemetry.error_events(error, command=args.command, duration_ms=duration)
    else:
        return
    telemetry.send(events)


def main(argv=None):
    args = build_parser().parse_args(argv)
    started = time.perf_counter()
    try:
        code = args.handler(args)
    except (BenchmarkError, ConfigError, DependencyError, GitError, GitHubError, OSError, ValueError, KeyError,
            TypeError, AttributeError, sqlite3.Error) as exc:
        message = " ".join(redact(str(exc)).split())
        print(f"codemurphy: {message}", file=sys.stderr)
        _report_telemetry(args, started, error=exc)
        return 2
    except KeyboardInterrupt:
        return 130
    _report_telemetry(args, started, code=code)
    return code
