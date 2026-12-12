"""Compare preparation and coverage on real local diffs with an empty model response."""
import argparse
import json
from pathlib import Path
from statistics import median

from codemurphy.config import load_config
from codemurphy.context import local_refs
from codemurphy.diff import from_unified
from codemurphy.gitlocal import commit_at, git, snapshot
from codemurphy.providers import Reply
from codemurphy.review import run_review


def measure(config, base, files):
    refs, warnings = local_refs(config, ".", base, files=files)
    sizes = []

    def offline(model, system, data, timeout, **options):
        sizes.append(len(system) + len(data))
        return Reply('{"findings":[]}', None, None)

    times = []
    for _ in range(9):
        sizes.clear()
        report = run_review(config, files, refs, provider=offline)
        times.append(report["wall_ms"])
    coverage = report["coverage"]
    return {"eligible": coverage["eligible_lines"], "prepared": coverage["reviewed_lines"],
            "partial": coverage["partial"], "calls": len(sizes), "prompt_chars": sum(sizes),
            "median_ms": median(times), "warnings": len(warnings), "input_sha256": report["input_sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Last commit of the ten changes to replay")
    parser.add_argument("configs", nargs="+", help="Local review configuration files")
    args = parser.parse_args()
    head = commit_at(".", args.revision)
    commits = git(".", "rev-list", "--first-parent", "--min-parents=1", "-10", head).decode().splitlines()
    if not commits:
        parser.error("Need at least one commit with a parent")
    results = {}
    for path in args.configs:
        config = load_config(Path(path).read_text(encoding="utf-8"))
        if not config.primary:
            parser.error(f"{path} requires a primary reviewer")
        rows = {}
        for sha in commits:
            base, _, patch = snapshot(".", sha + "^", sha, False)
            rows[sha] = measure(config, base, from_unified(patch))
        totals = {key: sum(row[key] for row in rows.values())
                  for key in ("eligible", "prepared", "partial", "calls", "prompt_chars", "warnings")}
        results[path] = {"totals": totals, "commits": rows}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
