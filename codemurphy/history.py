"""Local history stores IDs, outcomes, and telemetry rather than source or prompts."""
from collections import Counter, defaultdict
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3

from .config import RUBRIC, SEVERITIES
from .review import LEGACY_PROMPT_VERSION, PROMPT_VERSION, config_fingerprint, percentile95

VERDICTS = ("useful", "false-positive", "duplicate", "uncertain")
_MIN_INPUTS = 3


@contextmanager
def _db(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, repo TEXT NOT NULL, created_at TEXT NOT NULL,
                input_sha256 TEXT NOT NULL, mode TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS models (
                run_id TEXT REFERENCES runs(id), label TEXT, provider TEXT, model TEXT, stats TEXT,
                PRIMARY KEY (run_id, label)
            );
            CREATE TABLE IF NOT EXISTS findings (
                run_id TEXT REFERENCES runs(id), id TEXT, sources TEXT, verdict TEXT,
                PRIMARY KEY (run_id, id)
            );
            CREATE TABLE IF NOT EXISTS finding_scores (
                run_id TEXT, id TEXT, config_sha256 TEXT NOT NULL, prompt_version INTEGER NOT NULL,
                severity TEXT NOT NULL, confidence REAL NOT NULL,
                PRIMARY KEY (run_id, id),
                FOREIGN KEY (run_id, id) REFERENCES findings(run_id, id)
            );
            CREATE TABLE IF NOT EXISTS finding_topics (
                run_id TEXT, id TEXT, category TEXT NOT NULL, rule_indexes TEXT NOT NULL,
                PRIMARY KEY (run_id, id),
                FOREIGN KEY (run_id, id) REFERENCES finding_scores(run_id, id)
            );
        """)
        with conn:
            yield conn
    finally:
        conn.close()


def _rule_indexes(report):
    """Resolve scopes in memory. Only numeric indexes enter the database."""
    by_path = defaultdict(set)
    for batch in report.get("context_trace", []):
        for rule in batch.get("rules", []):
            index, paths = rule.get("index"), rule.get("matched_paths")
            if type(index) is int and 1 <= index <= 10 and isinstance(paths, list):
                for path in paths:
                    if isinstance(path, str):
                        by_path[path].add(index)
    return by_path


def record(path, report):
    if report.get("schema") != 1 or "run_id" not in report or report.get("skipped"):
        raise ValueError("Only completed CodeMurphy review reports can be recorded")
    with _db(path) as conn:
        inserted = conn.execute("INSERT OR IGNORE INTO runs VALUES (?, ?, ?, ?, ?)",
                                (report["run_id"], report["source"].get("repo", ""), report["created_at"],
                                 report["input_sha256"], report["mode"])).rowcount
        if not inserted:
            return
        fields = ("requests", "failed_requests", "findings", "rejected", "input_tokens", "output_tokens",
                  "estimated_usd", "latencies_ms")
        reviewers = dict(report["models"])
        if verification := report.get("verification"):
            reviewers[f"verify:{verification['reviewer']}"] = verification
        for model, stats in reviewers.items():
            conn.execute("INSERT INTO models VALUES (?, ?, ?, ?, ?)",
                         (report["run_id"], model, stats["provider"], stats["model"],
                          json.dumps({**{key: stats[key] for key in fields}, "billed_usd": stats.get("billed_usd"),
                                      "resolved_models": stats.get("resolved_models", [])},
                                     allow_nan=False)))
        conn.executemany("INSERT INTO findings (run_id, id, sources) VALUES (?, ?, ?)",
                         [(report["run_id"], i["id"], json.dumps(i["sources"])) for i in report["findings"]])
        # Comparison merges can inherit a different model's confidence. Static checks
        # never depend on the model threshold. Keep both out of calibration.
        if (report["mode"] == "primary" and re.fullmatch(r"[a-f0-9]{64}", report.get("config_sha256") or "")
                and type(report.get("prompt_version")) is int):
            indexes = _rule_indexes(report)
            for issue in report["findings"]:
                if issue["sources"] != [report["primary"]]:
                    continue
                score = issue["confidence"]
                if issue["severity"] not in SEVERITIES or type(score) not in (int, float) or not 0 <= score <= 1:
                    raise ValueError("Invalid finding severity or confidence")
                conn.execute("INSERT INTO finding_scores VALUES (?, ?, ?, ?, ?, ?)",
                             (report["run_id"], issue["id"], report["config_sha256"],
                              report["prompt_version"], issue["severity"], score))
                category = issue.get("category")
                if isinstance(category, str) and category in RUBRIC:
                    rules = sorted(indexes.get(issue.get("path"), ()))
                    conn.execute("INSERT INTO finding_topics VALUES (?, ?, ?, ?)",
                                 (report["run_id"], issue["id"], category, json.dumps(rules)))


def feedback(path, run_id, finding_id, verdict):
    if verdict not in VERDICTS:
        raise ValueError("Invalid feedback verdict")
    with _db(path) as conn:
        updated = conn.execute("UPDATE findings SET verdict=? WHERE run_id=? AND id=?",
                               (verdict, run_id, finding_id)).rowcount
        if not updated:
            raise ValueError("Finding not found in this run; record the review report first")


def calibrate(path, repo, config):
    """Replay the confidence filter on recorded primary findings, without model calls."""
    if not repo.strip() or not config.primary:
        raise ValueError("Calibration requires a repository and a configured primary reviewer")
    fingerprint = config_fingerprint(config)
    version = PROMPT_VERSION if config.anchored_evidence else LEGACY_PROMPT_VERSION
    votes, useful, errors = Counter(), set(), []
    categories, rules = defaultdict(set), defaultdict(lambda: defaultdict(set))
    ceiling = 1.0
    with _db(path) as conn:
        rows = conn.execute("""
            SELECT r.input_sha256, s.confidence, s.severity, f.verdict, t.category, t.rule_indexes
            FROM finding_scores s JOIN findings f USING (run_id, id)
            LEFT JOIN finding_topics t USING (run_id, id)
            JOIN runs r ON r.id=s.run_id
            WHERE r.repo=? AND s.config_sha256=? AND s.prompt_version=?
        """, (repo, fingerprint, version))
        for digest, score, severity, verdict, category, indexes in rows:
            votes[verdict or "unrated"] += 1
            if verdict == "false-positive" and category in config.categories:
                categories[category].add(digest)
                for index in json.loads(indexes):
                    if 1 <= index <= len(config.rules):
                        rules[category][index].add(digest)
            if verdict == "useful":
                useful.add(digest)
            if verdict == "false-positive" and severity in ("low", "medium"):
                errors.append((digest, score))
            else:
                ceiling = min(ceiling, score)

    recurring = [{"category": category, "inputs": len(inputs),
                  "rules": [{"index": index, "inputs": len(matched)}
                            for index, matched in sorted(rules[category].items()) if len(matched) >= _MIN_INPUTS]}
                 for category, inputs in sorted(categories.items()) if len(inputs) >= _MIN_INPUTS]
    result = {"repo": repo, "primary": config.primary, "config_sha256": fingerprint,
              "recurring_false_positives": recurring,
              "current_min_confidence": config.min_confidence, "findings": votes.total(),
              "feedback": dict(votes), "useful_inputs": len(useful), "minimum_inputs": _MIN_INPUTS,
              "proposal": None, "false_positives_removed": 0}
    # Require independent inputs on both sides. Replaying one noisy diff does
    # not justify a change. Stop at the smallest safe step of one percentage point.
    if len(useful) < _MIN_INPUTS:
        return {**result, "status": "insufficient_useful_inputs"}
    for step in range(1, 101):
        threshold = step / 100
        if not config.min_confidence < threshold <= ceiling:
            continue
        removed = [digest for digest, score in errors if score < threshold]
        if len(set(removed)) >= _MIN_INPUTS:
            return {**result, "status": "validate_on_holdout", "false_positives_removed": len(removed),
                    "proposal": {"review": {"min_confidence": threshold}}}
    return {**result, "status": "no_supported_increase"}


def metrics(path, repo=None):
    groups, rated = defaultdict(list), defaultdict(Counter)
    with _db(path) as conn:
        for label, provider, model, stats in conn.execute(
                "SELECT m.label, m.provider, m.model, m.stats FROM models m "
                "JOIN runs r ON r.id=m.run_id WHERE (? IS NULL OR r.repo=?)", (repo, repo)):
            groups[(label, provider, model)].append(json.loads(stats))
        for label, provider, model, sources, verdict in conn.execute(
                "SELECT m.label, m.provider, m.model, f.sources, f.verdict FROM models m "
                "JOIN findings f ON f.run_id=m.run_id JOIN runs r ON r.id=m.run_id "
                "WHERE f.verdict IS NOT NULL AND (? IS NULL OR r.repo=?)", (repo, repo)):
            if label in json.loads(sources):
                rated[(label, provider, model)][verdict] += 1
    rows = []
    for key, stats in sorted(groups.items()):
        votes = {v: rated[key][v] for v in VERDICTS}
        valid = votes["useful"] + votes["false-positive"] + votes["duplicate"]
        costs = [x["estimated_usd"] for x in stats]
        billed = [x.get("billed_usd") for x in stats]
        def known_total(field):
            values = [s[field] for s in stats]
            return sum(values) if all(x is not None for x in values) else None
        rows.append({"id": key[0], "provider": key[1], "model": key[2], "runs": len(stats),
                     "requests": known_total("requests"), "failed_requests": known_total("failed_requests"),
                     "findings": known_total("findings"), "rejected": known_total("rejected"),
                     "input_tokens": known_total("input_tokens"), "output_tokens": known_total("output_tokens"),
                     "p95_latency_ms": percentile95([ms for s in stats for ms in s["latencies_ms"]]),
                     "cost_usd": round(sum(costs), 10) if all(c is not None for c in costs) else None,
                     "priced_runs": sum(c is not None for c in costs),
                     "billed_usd": round(sum(billed), 10) if all(c is not None for c in billed) else None,
                     "billed_runs": sum(c is not None for c in billed),
                     "reported_versions": dict(sorted(Counter(v for s in stats for v in s.get("resolved_models", [])).items())),
                     "feedback": votes, "rated_findings": valid,
                     "useful_rate": round(votes["useful"] / valid, 6) if valid else None})
    return rows
