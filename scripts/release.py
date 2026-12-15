#!/usr/bin/env python3
"""Create the missing version tags and GitHub releases of CodeMurphy.

The version lives in ``pyproject.toml`` (and must match
``codemurphy/__init__.py``). Each version gets the tag ``v<version>`` on the
first commit of the first-parent history of the branch that carried it, and
a GitHub release whose notes are that commit's message.

The script is idempotent: a tag that already exists is never moved (a tag on
another commit is reported and kept), and a release that already exists is
left alone. It talks to the GitHub REST API with only the standard library,
so the runner needs no ``gh`` CLI and no push credentials for git.

Usage (from the repository root, with full history):

    python3 scripts/release.py plan              # print what would happen
    python3 scripts/release.py apply             # create tags and releases
    python3 scripts/release.py apply --only-head # only the current version

``apply`` needs ``GITHUB_TOKEN`` (contents: write) and ``GITHUB_REPOSITORY``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
PYPROJECT_RE = re.compile(r'^version\s*=\s*"([^"]+)"\s*$', re.MULTILINE)
INIT_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"\s*$', re.MULTILINE)
TRAILER_RE = re.compile(
    r"^(co-authored-by|claude-session|signed-off-by):", re.IGNORECASE
)


class ReleaseError(Exception):
    pass


# --------------------------------------------------------------------------
# Pure helpers (unit tested)
# --------------------------------------------------------------------------


def parse_version(text: str) -> tuple[int, int, int]:
    match = VERSION_RE.match(text.strip())
    if not match:
        raise ReleaseError(f"not a MAJOR.MINOR.PATCH version: {text!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def pyproject_version(text: str) -> str | None:
    """Version of the ``[project]`` table, or None when absent."""
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            match = PYPROJECT_RE.match(stripped)
            if match:
                return match.group(1)
    return None


def init_version(text: str) -> str | None:
    match = INIT_RE.search(text)
    return match.group(1) if match else None


def tag_name(version: str) -> str:
    return f"v{version}"


def first_commits_per_version(
    history: list[tuple[str, str | None]],
) -> list[tuple[str, str]]:
    """Map an oldest-first list of (sha, version) to (version, first sha).

    A version counts from the commit where it first appears. A version that
    shows up again later (a revert) keeps its first commit. Commits without a
    readable version are skipped.
    """
    seen: dict[str, str] = {}
    for sha, version in history:
        if not version or version in seen:
            continue
        try:
            parse_version(version)
        except ReleaseError:
            continue
        seen[version] = sha
    return sorted(seen.items(), key=lambda item: parse_version(item[0]))


def release_notes(message: str, previous_tag: str | None, tag: str, repo: str) -> str:
    """Release body from a squash-merge commit message."""
    lines = message.strip().splitlines()
    kept = [line for line in lines if not TRAILER_RE.match(line.strip())]
    while kept and not kept[-1].strip():
        kept.pop()
    subject = kept[0] if kept else tag
    body = "\n".join(kept[1:]).strip()
    parts = [f"## {subject}"]
    if body:
        parts.append(body)
    if previous_tag:
        parts.append(
            f"**Mudanças:** https://github.com/{repo}/compare/{previous_tag}...{tag}"
        )
    return "\n\n".join(parts) + "\n"


@dataclass
class Action:
    version: str
    tag: str
    sha: str
    create_tag: bool
    create_release: bool
    latest: bool
    previous_tag: str | None
    warnings: list[str] = field(default_factory=list)


def plan(
    versions: list[tuple[str, str]],
    existing_tags: dict[str, str],
    existing_releases: set[str],
    only_version: str | None = None,
) -> list[Action]:
    """Decide which tags and releases to create.

    ``versions`` is (version, sha) sorted ascending, ``existing_tags`` maps a
    tag to the commit it points at, ``existing_releases`` holds the tags that
    already have a release. The newest version is marked latest.
    """
    actions: list[Action] = []
    newest = versions[-1][0] if versions else None
    previous: str | None = None
    for version, sha in versions:
        tag = tag_name(version)
        if only_version is None or version == only_version:
            warnings: list[str] = []
            target = sha
            create_tag = tag not in existing_tags
            if not create_tag and existing_tags[tag] != sha:
                target = existing_tags[tag]
                warnings.append(
                    f"{tag} já existe em {target[:7]}, não em {sha[:7]}; a tag não é movida"
                )
            action = Action(
                version=version,
                tag=tag,
                sha=target,
                create_tag=create_tag,
                create_release=tag not in existing_releases,
                latest=version == newest,
                previous_tag=previous,
                warnings=warnings,
            )
            if action.create_tag or action.create_release or action.warnings:
                actions.append(action)
        previous = tag
    return actions


# --------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------


def git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    )
    return result.stdout


def git_show(sha: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "show", f"{sha}:{path}"], capture_output=True, text=True
    )
    return result.stdout if result.returncode == 0 else None


def version_history(ref: str) -> list[tuple[str, str | None]]:
    shas = git(
        "log", "--first-parent", "--reverse", "--format=%H", ref, "--", "pyproject.toml"
    ).split()
    history = []
    for sha in shas:
        text = git_show(sha, "pyproject.toml")
        history.append((sha, pyproject_version(text) if text else None))
    return history


def head_version(ref: str) -> str:
    project = git_show(ref, "pyproject.toml")
    package = git_show(ref, "codemurphy/__init__.py")
    version = pyproject_version(project or "")
    if not version:
        raise ReleaseError("pyproject.toml sem version em [project]")
    parse_version(version)
    package_version = init_version(package or "")
    if package_version != version:
        raise ReleaseError(
            f"pyproject.toml diz {version} mas codemurphy/__init__.py diz {package_version}"
        )
    return version


# --------------------------------------------------------------------------
# GitHub API
# --------------------------------------------------------------------------


class GitHub:
    def __init__(self, repo: str, token: str, api: str = "https://api.github.com"):
        self.repo = repo
        self.token = token
        self.api = api.rstrip("/")

    def request(self, method: str, path: str, body: dict | None = None):
        url = f"{self.api}/repos/{self.repo}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "codemurphy-release")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw) if raw else None
            except ValueError:
                payload = raw.decode(errors="replace")
            return error.code, payload

    def paged(self, path: str) -> list:
        items: list = []
        page = 1
        while True:
            sep = "&" if "?" in path else "?"
            status, payload = self.request("GET", f"{path}{sep}per_page=100&page={page}")
            if status != 200:
                raise ReleaseError(f"GET {path} falhou: {status} {payload}")
            items.extend(payload)
            if len(payload) < 100:
                return items
            page += 1

    def tags(self) -> dict[str, str]:
        """Tag name -> commit sha (annotated tags peeled)."""
        refs = self.paged("/git/matching-refs/tags/v")
        tags: dict[str, str] = {}
        for ref in refs:
            name = ref["ref"].removeprefix("refs/tags/")
            obj = ref["object"]
            sha = obj["sha"]
            if obj["type"] == "tag":
                status, payload = self.request("GET", f"/git/tags/{sha}")
                if status == 200:
                    sha = payload["object"]["sha"]
            tags[name] = sha
        return tags

    def release_tags(self) -> set[str]:
        return {release["tag_name"] for release in self.paged("/releases")}

    def create_tag(self, tag: str, sha: str, message: str) -> None:
        status, payload = self.request(
            "POST",
            "/git/tags",
            {"tag": tag, "message": message, "object": sha, "type": "commit"},
        )
        if status != 201:
            raise ReleaseError(f"criar objeto da tag {tag} falhou: {status} {payload}")
        status, payload = self.request(
            "POST", "/git/refs", {"ref": f"refs/tags/{tag}", "sha": payload["sha"]}
        )
        if status == 422 and "already exists" in json.dumps(payload):
            return  # created by a concurrent run
        if status != 201:
            raise ReleaseError(f"criar ref da tag {tag} falhou: {status} {payload}")

    def create_release(self, tag: str, sha: str, body: str, latest: bool) -> str:
        status, payload = self.request(
            "POST",
            "/releases",
            {
                "tag_name": tag,
                **({"target_commitish": sha} if sha else {}),
                "name": tag,
                "body": body,
                "draft": False,
                "prerelease": False,
                "make_latest": "true" if latest else "false",
            },
        )
        if status == 422 and "already_exists" in json.dumps(payload):
            return ""
        if status != 201:
            raise ReleaseError(f"criar release {tag} falhou: {status} {payload}")
        return payload.get("html_url", "")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def summary(actions: list[Action]) -> str:
    if not actions:
        return "Nada a fazer: todas as versões já têm tag e release."
    lines = []
    for action in actions:
        steps = []
        if action.create_tag:
            steps.append("tag")
        if action.create_release:
            steps.append("release" + (" (latest)" if action.latest else ""))
        what = " + ".join(steps) or "nada"
        lines.append(f"- {action.tag} em {action.sha[:7]}: {what}")
        lines.extend(f"  aviso: {warning}" for warning in action.warnings)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["plan", "apply"])
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument(
        "--only-head", action="store_true", help="só a versão atual, sem backfill"
    )
    args = parser.parse_args(argv)

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not repo or not token:
        print("GITHUB_REPOSITORY e GITHUB_TOKEN são obrigatórios", file=sys.stderr)
        return 2

    try:
        current = head_version(args.ref)
        versions = first_commits_per_version(version_history(args.ref))
        github = GitHub(repo, token, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
        actions = plan(
            versions,
            github.tags(),
            github.release_tags(),
            only_version=current if args.only_head else None,
        )
        print(f"Versão atual: {current}")
        print(summary(actions))
        for action in actions:
            for warning in action.warnings:
                print(f"::warning::{warning}")
        if args.command == "plan":
            return 0
        failures: list[str] = []
        for action in actions:
            try:
                message = git("log", "-1", "--format=%B", action.sha)
                if action.create_tag:
                    github.create_tag(action.tag, action.sha, f"CodeMurphy {action.tag}")
                    print(f"Tag {action.tag} criada em {action.sha[:7]}")
                if action.create_release:
                    url = github.create_release(
                        action.tag,
                        # An existing tag fixes the commit; sending it again is not needed.
                        action.sha if action.create_tag else "",
                        release_notes(message, action.previous_tag, action.tag, repo),
                        action.latest,
                    )
                    print(f"Release {action.tag} publicada {url}".rstrip())
            except ReleaseError as error:
                # One version that fails must not stop the others.
                failures.append(str(error))
                print(f"::error::{error}")
        if failures:
            print(f"{len(failures)} versão(ões) falharam", file=sys.stderr)
            return 1
    except (ReleaseError, subprocess.CalledProcessError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
