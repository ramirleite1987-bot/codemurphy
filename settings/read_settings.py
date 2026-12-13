"""Read the workflow settings of a CodeMurphy config from the trusted base branch.

Used by settings/action.yml, which a caller workflow runs in a small first job so that the panel can
choose where the review jobs run and whether the model review is on, without repository variables.
Standard library only: it runs with `python3 -I` before any setup step.

Outputs (GITHUB_OUTPUT): runs-on (a JSON value for runs-on: fromJSON(...)), runner, review, publish and
review-mode.
"""
import base64
import json
import os
import sys
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

# Must name exactly the runners of codemurphy.config.RUNNERS (a test keeps them in step).
RUNNER_LABELS = {
    "github": "ubuntu-latest",
    "vps": ["self-hosted", "linux", "x64", "vps"],
    "vps-review": ["self-hosted", "linux", "x64", "vps-review"],
}
REVIEW_MODES = ("comment", "approve-reject")
LIMIT = 256_000


def settings(config, default_runner):
    """Turn a parsed config into the outputs. Invalid settings fall back to the defaults with a warning."""
    warnings = []
    workflow = config.get("workflow") if isinstance(config, dict) else None
    if workflow is None:
        workflow = {}
    if not isinstance(workflow, dict):
        warnings.append("workflow must be an object; using the defaults")
        workflow = {}
    runner = workflow.get("runner", default_runner)
    if runner not in RUNNER_LABELS:
        warnings.append(f"workflow.runner must be one of {', '.join(RUNNER_LABELS)}; using {default_runner}")
        runner = default_runner
    review = workflow.get("review", True)
    if type(review) is not bool:
        warnings.append("workflow.review must be true or false; leaving the review on")
        review = True
    publish = workflow.get("publish", False)
    if type(publish) is not bool:
        warnings.append("workflow.publish must be true or false; keeping the review in observation")
        publish = False
    mode = workflow.get("review_mode", "comment")
    if mode not in REVIEW_MODES:
        warnings.append(f"workflow.review_mode must be one of {', '.join(REVIEW_MODES)}; using comment")
        mode = "comment"
    return {"runs-on": json.dumps(RUNNER_LABELS[runner], separators=(",", ":")), "runner": runner,
            "review": "true" if review else "false", "publish": "true" if publish else "false",
            "review-mode": mode}, warnings


def fetch(repo, ref, path, token, opener=urlopen):
    url = f"https://api.github.com/repos/{repo}/contents/{quote(path)}?ref={quote(ref, safe='')}"
    request = Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                                    "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "codemurphy-settings"})
    try:
        with opener(request, timeout=20) as response:
            raw = response.read(LIMIT + 1)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if len(raw) > LIMIT:
        raise ValueError("the config is too large")
    doc = json.loads(raw)
    return json.loads(base64.b64decode(doc.get("content") or "").decode("utf-8"))



def main(env=os.environ, opener=urlopen):
    default_runner = env.get("CM_DEFAULT_RUNNER") or "github"
    if default_runner not in RUNNER_LABELS:
        print(f"::error::default-runner must be one of {', '.join(RUNNER_LABELS)}", file=sys.stderr)
        return 2
    path = env.get("CM_CONFIG") or ".codemurphy.json"
    if path.startswith("/") or ".." in path.split("/"):
        print("::error::config-path must be a repository-relative path", file=sys.stderr)
        return 2
    try:
        config = fetch(env["GITHUB_REPOSITORY"], env["CM_TRUSTED_BASE"], path, env["CM_TOKEN"], opener)
    except (OSError, ValueError) as exc:
        print(f"::warning title=CodeMurphy::Could not read {path} from {env['CM_TRUSTED_BASE']} ({exc}); "
              "using the default settings", file=sys.stderr)
        config = None
    outputs, warnings = settings(config or {}, default_runner)
    for warning in warnings:
        print(f"::warning title=CodeMurphy::{warning}", file=sys.stderr)
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        for key, value in outputs.items():
            file.write(f"{key}={value}\n")
    print(f"CodeMurphy settings: runner {outputs['runner']}, model review {outputs['review']}, "
          f"publish {outputs['publish']}, review mode {outputs['review-mode']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
