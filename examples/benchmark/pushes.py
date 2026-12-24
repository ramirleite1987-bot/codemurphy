"""Count what reviewing each push of a repository's PRs sends to the model, with an empty model response."""
import argparse
from collections import Counter
import json
from pathlib import Path

from codemurphy.config import load_config
from codemurphy.context import local_refs
from codemurphy.diff import from_unified, reviewable
from codemurphy.gitlocal import snapshot
from codemurphy.providers import Reply
from codemurphy.reuse import Memory
from codemurphy.review import run_review

_COVERAGE = ("eligible_lines", "reviewed_lines", "reused_lines", "skipped_lines", "partial")


def replay(config, number, pushes):
    """The totals of one PR. With review.reuse_unchanged each push starts from what the one before it left."""
    totals, state = Counter(), []

    def offline(model, system, data, timeout, **options):
        totals.update(calls=1, instruction_chars=len(system), input_chars=len(data))
        return Reply('{"findings":[]}', None, None)
    for base, head in pushes:
        base, head, patch = snapshot(".", base, head, False)
        files = from_unified(patch)
        refs, _ = local_refs(config, ".", base, files=files)
        eligible, memory, kept = reviewable(files, config)[0], None, None
        if config.reuse_unchanged:
            memory = Memory("offline-credential-of-no-provider", "owner/repo", number, config, refs)
            kept, _ = memory.keep(eligible, memory.read(state))
        report = run_review(config, files, refs, provider=offline, kept=kept)
        if memory:
            state = [memory.write(head, eligible, report["clean_files"], 0)]
        totals.update(pushes=1, **{key: int(report["coverage"].get(key, 0)) for key in _COVERAGE})
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", help='JSON file with {"pull_requests": {"1": [["base", "head"], ...]}}, oldest push first')
    parser.add_argument("configs", nargs="+", help="Configuration files, or the configuration itself as JSON")
    args = parser.parse_args()
    history = json.loads(Path(args.history).read_text(encoding="utf-8"))["pull_requests"]
    for value in args.configs:
        raw = json.loads(value if value.lstrip().startswith("{") else Path(value).read_text(encoding="utf-8"))
        config = load_config({"models": [{"id": "offline", "model": "offline"}], **raw})
        totals = Counter()
        for number, pushes in history.items():
            totals.update(replay(config, int(number), pushes))
        chars = totals["instruction_chars"] + totals["input_chars"]
        print(json.dumps({"config": value, **{key: totals[key] for key in ("pushes", "calls")}, "chars": chars,
                          **{key: totals[key] for key in ("instruction_chars", "input_chars", *_COVERAGE)}}))


if __name__ == "__main__":
    main()
