"""Read PRs from GitHub and publish reviews against a stable snapshot."""
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import re
from threading import Lock

from . import reuse
from .config import SHA, repo_name, safe_path, sensitive_path
from .context import MAX_CONTEXT_BYTES, MAX_EXCERPT_SOURCE_BYTES, project_excerpts, python_refs, reference
from .diff import parse_patch
from .explore import MAX_FILE_BYTES, Repository, ToolError
from .gitlocal import GitError
from .http import RequestError, json_request
from .render import UNCONFIRMED, comment, markdown, notice, notice_done, safe_replacement, verdict_summary
from .review import publication_findings, unresolved_serious

REVIEW_MODES = ("comment", "approve-reject")
_REVIEW_STATES = {"COMMENT": "COMMENTED", "APPROVE": "APPROVED", "REQUEST_CHANGES": "CHANGES_REQUESTED"}
_MARKER = re.compile(r"<!-- codemurphy:[a-f0-9]{40}:([a-f0-9]{40}) -->")
_FINGERPRINT = re.compile(r"<!-- codemurphy-finding:([a-f0-9]{24}) -->")
_NOTICE = "<!-- codemurphy-notice -->"
_COMPARE_FILE_LIMIT = 300
# GitHub refuses a longer review or comment.
_BODY_LIMIT = 65536
_NO_SUCH_PATH = "Context path does not exist at the pinned commit"


class GitHubError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Skipped(GitHubError):
    pass


class PublicationWithheld(GitHubError):
    pass


class GitHub:
    def __init__(self, token=None, transport=json_request):
        self.transport = transport
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "CodeMurphy"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self._trees = {}
        self._commits = {}

    def request(self, path, body=None, *, method=None):
        try:
            return self.transport("https://api.github.com" + path, headers={
                **self.headers, **({"Content-Type": "application/json"} if body is not None else {})},
                method=method or ("POST" if body is not None else "GET"), body=body, limit=8_000_000)
        except RequestError as exc:
            raise GitHubError(f"GitHub {exc}", exc.status) from None

    def graphql(self, query, variables):
        answer = self.request("/graphql", {"query": query, "variables": variables})
        if not isinstance(answer, dict) or answer.get("errors") or not isinstance(answer.get("data"), dict):
            raise GitHubError("GitHub GraphQL request failed")
        return answer["data"]

    def blob(self, repo, commit, path, limit=MAX_CONTEXT_BYTES):
        if not repo_name(repo) or not SHA.fullmatch(commit) or not safe_path(path) or sensitive_path(path):
            raise GitHubError("GitHub context requires a safe path and a pinned commit")
        root = f"/repos/{repo}/git"
        key = (repo, commit)
        try:
            if key not in self._commits:
                doc = self.request(f"{root}/commits/{commit}")
                tree = doc["tree"]["sha"]
                if doc["sha"] != commit or not SHA.fullmatch(tree):
                    raise GitHubError("GitHub did not resolve the exact context commit")
                self._commits[key] = tree
            current = self._commits[key]
            segments = path.split("/")
            for i, name in enumerate(segments):
                tree_key = (repo, current)
                if tree_key not in self._trees:
                    tree = self.request(f"{root}/trees/{current}")
                    if tree.get("truncated"):
                        raise GitHubError("GitHub tree is truncated; cannot verify the context path")
                    self._trees[tree_key] = {e["path"]: e for e in tree["tree"]}
                entry = self._trees[tree_key].get(name)
                if not entry:
                    raise GitHubError(_NO_SUCH_PATH, 404)
                current = entry["sha"]
                if not SHA.fullmatch(current):
                    raise GitHubError("Invalid GitHub tree object")
                if i + 1 < len(segments):
                    if entry["type"] != "tree":
                        raise GitHubError("Context path does not resolve through a directory")
                elif entry["type"] != "blob" or entry["mode"] not in ("100644", "100755"):
                    raise GitHubError("Context path must be a regular file")
            if entry.get("size", 0) > limit:
                raise GitHubError("Context file exceeds its size limit", 413)
            data = self.request(f"{root}/blobs/{current}")
            if data["encoding"] != "base64" or data.get("sha") != current or data["size"] > limit:
                raise GitHubError("Invalid or oversized context blob")
            raw = base64.b64decode("".join(data["content"].split()), validate=True)
            if len(raw) != data["size"]:
                raise GitHubError("GitHub context blob is incomplete")
            return raw
        except (TypeError, AttributeError, KeyError, ValueError):
            raise GitHubError("Invalid GitHub object response") from None

    def linked_refs(self, linked):
        meta = self.request(f"/repos/{linked.repo}")
        public = isinstance(meta, dict) and meta.get("private") is False and meta.get("visibility") == "public"
        return [reference(f"{linked.id}:{i}", linked.repo, linked.commit, path,
                          self.blob(linked.repo, linked.commit, path), private=not public)
                for i, path in enumerate(linked.files, 1)]


@dataclass(frozen=True)
class _PullTarget:
    base_ref: str
    base_repo: str
    head_repo: str | None
    draft: bool | None
    base_repo_id: int | None
    head_repo_id: int | None


@dataclass(frozen=True)
class Pull:
    repo: str
    number: int
    base: str
    head: str
    files: tuple
    text: str
    target: _PullTarget | None = None
    diff_base: str | None = None
    author: str = ""
    author_is_bot: bool = False
    labels: tuple[str, ...] = ()
    changed_lines: int = 0

    @property
    def endpoint(self):
        return f"/repos/{self.repo}/pulls/{self.number}"

    @property
    def marker(self):
        return f"<!-- codemurphy:{self.base}:{self.head} -->"


class PullFiles(Repository):
    """The files of a PR after the change, read one at a time through the API: enough to check findings, without
    fetching the repository.

    `fetch` gives the repository to look for names in. It is called once, when the first finding needs it.
    """
    searchable = False

    def __init__(self, api, pull, config, fetch=None):
        super().__init__(None, pull.head, pull.files, config, name=pull.repo)
        self.api = api
        self.failed = {}
        self._fetch, self._fetched, self._fetching = fetch, None, Lock()

    def uses(self, names):
        with self._fetching:
            fetch, self._fetch = self._fetch, None
            if fetch:
                try:
                    self._fetched = fetch()
                except (GitError, OSError):
                    self.unsearched = True
        if self._fetched is None:
            return []
        found = self._fetched.uses(names)
        self.unsearched |= self._fetched.unsearched
        return found

    def _blob(self, path):
        if self._fetched is not None and path not in self._fetched.absent:
            return self._fetched._blob(path)
        if path not in self.failed:
            try:
                return self.api.blob(self.name, self.commit, path, limit=MAX_FILE_BYTES)
            except GitHubError as exc:
                self.failed[path] = exc
        reason = str(self.failed[path])
        raise ToolError(f"{path} does not exist after the change." if reason == _NO_SUCH_PATH else
                        f"{path} could not be read ({reason}).")

    def problems(self):
        """Why some files could not be read, besides being deleted or too large."""
        return sorted({str(exc) for exc in self.failed.values() if exc.status != 413} - {_NO_SUCH_PATH})


def _identity(metadata):
    try:
        base, head = metadata["base"]["sha"], metadata["head"]["sha"]
        if not SHA.fullmatch(base) or not SHA.fullmatch(head):
            raise ValueError
        return base, head
    except (KeyError, TypeError, ValueError):
        raise GitHubError("Invalid GitHub PR commit metadata") from None


def _target(metadata):
    try:
        base_ref = metadata["base"]["ref"]
        base_repo = metadata["base"]["repo"]
        head_repo = metadata["head"]["repo"]
        base_name = base_repo["full_name"]
        head_name = head_repo["full_name"] if head_repo is not None else None
        draft = metadata.get("draft")
        if (not isinstance(base_ref, str) or not base_ref or not repo_name(base_name) or
                (head_repo is not None and not repo_name(head_name)) or
                (draft is not None and type(draft) is not bool)):
            raise ValueError
        return _PullTarget(base_ref, base_name.casefold(), head_name.casefold() if head_name else None,
                           draft, base_repo.get("id"), head_repo.get("id") if head_repo is not None else None)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise GitHubError("Invalid GitHub PR target metadata") from None


def _pinned_compare(api, repo, base, head):
    comparison = api.request(f"/repos/{repo}/compare/{base}...{head}?per_page=1")
    if comparison["base_commit"]["sha"] != base:
        raise GitHubError("GitHub compare did not return the pinned base commit")
    merge_base = comparison["merge_base_commit"]["sha"]
    if not isinstance(merge_base, str) or not SHA.fullmatch(merge_base):
        raise GitHubError("GitHub compare did not return a valid merge base")
    if comparison.get("truncated"):
        raise GitHubError("GitHub compare returned a truncated diff")
    return merge_base, comparison


def _pinned_files(api, repo, base, head):
    merge_base, comparison = _pinned_compare(api, repo, base, head)
    # The PR shows changes from the merge base. Pin both endpoints of
    # that diff explicitly when the base branch has advanced or diverged.
    if merge_base != base:
        verified_base, comparison = _pinned_compare(api, repo, merge_base, head)
        if verified_base != merge_base:
            raise GitHubError("GitHub compare did not verify the PR merge base")
    return merge_base, comparison["files"]


def snapshot(api, repo, number, *, expected_head=None, expected_base=None, trusted_base=None, allow_forks=False,
             pinned_diff=False):
    if not repo_name(repo) or type(number) is not int or not 1 <= number <= 10**9:
        raise GitHubError("GitHub review requires owner/repo and a positive PR number")
    endpoint = f"/repos/{repo}/pulls/{number}"
    metadata = api.request(endpoint)
    base, head = _identity(metadata)
    try:
        if metadata["state"] != "open":
            raise Skipped("PR is closed")
        if expected_head is not None and head != expected_head:
            raise Skipped("Event was superseded by a newer PR head")
        if expected_base is not None and base != expected_base:
            raise Skipped("The selected PR base commit changed")
        target = _target(metadata)
        if target.base_repo != repo.casefold():
            raise GitHubError("PR base repository does not match the requested repository")
        if trusted_base is not None and target.base_ref != trusted_base:
            raise Skipped("PR base branch is outside the trusted configuration")
        if not allow_forks and target.head_repo != repo.casefold():
            raise Skipped("Fork PR reviews are disabled")
        count = metadata["changed_files"]
        limit = 300 if pinned_diff else 500
        if type(count) is not int or not 0 <= count <= limit:
            raise GitHubError(f"PR exceeds the GitHub review limit of {limit} changed files")
        diff_base = None
        if pinned_diff:
            diff_base, files = _pinned_files(api, repo, base, head)
            pages = (files,)
        else:
            pages = (api.request(f"{endpoint}/files?per_page=100&page={i+1}") for i in range((count + 99) // 100))
        patches, names = [], set()
        for page in pages:
            if not isinstance(page, list):
                raise ValueError
            for entry in page:
                path, additions, deletions = entry["filename"], entry["additions"], entry["deletions"]
                if (not isinstance(path, str) or path in names or
                        any(type(v) is not int or not 0 <= v <= 10**8 for v in (additions, deletions))):
                    raise ValueError
                patch = entry.get("patch")
                if patch is not None and not isinstance(patch, str):
                    raise ValueError
                previous = entry.get("previous_filename")
                if previous is not None and not isinstance(previous, str):
                    raise ValueError
                if entry.get("status") in ("renamed", "copied") and not previous:
                    raise GitHubError("GitHub did not provide the source path for a renamed file")
                names.add(path)
                patches.append(parse_patch(path, patch, additions + deletions, previous))
        if len(patches) != count:
            raise GitHubError("GitHub returned an incomplete or changed PR file list")
        latest = api.request(endpoint)
        if (_identity(latest) != (base, head) or latest.get("state") != "open" or
                _target(latest) != target or latest.get("changed_files") != count):
            raise GitHubError("PR changed while reading the diff; rerun on the current PR")
        title = metadata.get("title") or ""
        body = metadata.get("body") or ""
        user = metadata.get("user") or {}
        author = user.get("login") if isinstance(user.get("login"), str) else ""
        labels = tuple(x["name"] for x in metadata.get("labels") or [] if isinstance(x, dict) and isinstance(x.get("name"), str))
        changed = sum(p.expected for p in patches if isinstance(p.expected, int))
        return Pull(repo, number, base, head, tuple(patches), (title + "\n\n" + body)[:12000],
                    target=target, diff_base=diff_base, author=author,
                    author_is_bot=user.get("type") == "Bot" or author.casefold().endswith("[bot]"),
                    labels=labels, changed_lines=changed)
    except (TypeError, ValueError, KeyError, AttributeError):
        raise GitHubError("Invalid GitHub PR metadata or file response") from None


def github_refs(api, context_api, pull, config, *, files=None):
    refs, warnings = [], []
    for i, path in enumerate(config.files, 1):
        try:
            raw = api.blob(pull.repo, pull.base, path)
        except GitHubError as exc:
            if exc.status == 413:
                # A whole file over the limit is left out; context.excerpts can still send part of it.
                warnings.append(f"Project context over {MAX_CONTEXT_BYTES} bytes, left out: {path}")
                continue
            if exc.status != 404:
                raise
            warnings.append(f"Project context missing at the base commit: {path}")
            continue
        refs.append(reference(f"project:{i}", pull.repo, pull.base, path, raw))
    def read_blob(path):
        try:
            return api.blob(pull.repo, pull.base, path, limit=MAX_EXCERPT_SOURCE_BYTES)
        except GitHubError as exc:
            if exc.status != 404:
                raise
            return None
    excerpts, excerpt_warnings = project_excerpts(config, pull.repo, pull.base, read_blob)
    refs.extend(excerpts)
    warnings.extend(excerpt_warnings)
    # Unlike policy excerpts, a Python definition must line up with the old side of the diff.
    diff_base = getattr(pull, "diff_base", None) or pull.base
    def read_python(path, limit):
        try:
            return api.blob(pull.repo, diff_base, path, limit=limit)
        except GitHubError as exc:
            if exc.status not in (404, 413):
                raise
            return None
    sources, source_warnings = python_refs(config, pull.repo, diff_base, read_python, files)
    refs.extend(sources)
    warnings.extend(source_warnings)
    for linked in config.linked:
        if linked.local:
            raise GitHubError("Local linked repositories are unavailable in GitHub reviews")
        refs.extend(context_api.linked_refs(linked))
    return refs, warnings


def _verify(api, pull):
    metadata = api.request(pull.endpoint)
    if (_identity(metadata) != (pull.base, pull.head) or metadata.get("state") != "open" or
            (pull.target is not None and _target(metadata) != pull.target) or
            (pull.diff_base is not None and metadata.get("changed_files") != len(pull.files))):
        raise GitHubError("PR changed before publication; no review was posted")
    return metadata


def review_publisher(api, publisher=None):
    if publisher is None:
        publisher = api.request("/user").get("login")
    if not isinstance(publisher, str) or not publisher:
        raise GitHubError("Cannot identify the GitHub review publisher")
    return publisher


def already_reviewed(api, pull, publisher, *, event="COMMENT"):
    state = _REVIEW_STATES[event]
    matches_latest = False
    for page in range(1, 11):
        reviews = api.request(f"{pull.endpoint}/reviews?per_page=100&page={page}")
        if not isinstance(reviews, list):
            raise GitHubError("Invalid GitHub review list")
        for review in reviews:
            if (review.get("user") or {}).get("login", "").casefold() != publisher.casefold():
                continue
            submitted = review.get("state")
            exact = pull.marker in (review.get("body") or "").splitlines()
            if event == "COMMENT":
                if submitted in (None, state) and exact:
                    return True
            elif submitted in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                # GitHub lists reviews in chronological order. A later verdict or
                # dismissal means an older match cannot stand in for this review.
                matches_latest = submitted == state and exact and review.get("commit_id") == pull.head
        if len(reviews) < 100:
            return matches_latest
    raise GitHubError("Too many existing reviews to deduplicate safely")


def reviews_since(api, pull, publisher, since_iso):
    """How many CodeMurphy reviews the publisher submitted on this PR at or after `since_iso`."""
    count = 0
    for page in range(1, 11):
        reviews = api.request(f"{pull.endpoint}/reviews?per_page=100&page={page}")
        if not isinstance(reviews, list):
            raise GitHubError("Invalid GitHub review list")
        for review in reviews:
            if (review.get("user") or {}).get("login", "").casefold() != publisher.casefold():
                continue
            submitted = review.get("submitted_at")
            body = (review.get("body") or "").splitlines()
            if isinstance(submitted, str) and submitted >= since_iso and any(_MARKER.fullmatch(x) for x in body):
                count += 1
        if len(reviews) < 100:
            return count
    raise GitHubError("Too many existing reviews to count safely")


def last_reviewed_head(api, pull, publisher):
    """Head of the publisher's latest CodeMurphy review on this PR, or None."""
    latest = None
    for page in range(1, 11):
        reviews = api.request(f"{pull.endpoint}/reviews?per_page=100&page={page}")
        if not isinstance(reviews, list):
            raise GitHubError("Invalid GitHub review list")
        for review in reviews:
            if (review.get("user") or {}).get("login", "").casefold() != publisher.casefold():
                continue
            for line in (review.get("body") or "").splitlines():
                match = _MARKER.fullmatch(line)
                # The marker and the commit GitHub attached must agree before the
                # head counts as reviewed; reviews arrive in chronological order.
                if match and review.get("commit_id") == match[1]:
                    latest = match[1]
        if len(reviews) < 100:
            return latest
    raise GitHubError("Too many existing reviews to find the last reviewed commit")


def changed_since(api, pull, since):
    """Paths changed after `since` on the way to the PR head, or None when only a full review is safe."""
    if not SHA.fullmatch(since or ""):
        raise GitHubError("Incremental review requires a reviewed commit SHA")
    if since == pull.head:
        return frozenset()
    try:
        comparison = api.request(f"/repos/{pull.repo}/compare/{since}...{pull.head}")
    except GitHubError as exc:
        # A force-push can leave the old head unreachable or unrelated.
        if exc.status in (404, 422):
            return None
        raise
    try:
        if (comparison["status"] != "ahead" or comparison["merge_base_commit"]["sha"] != since or
                comparison.get("truncated")):
            return None
        files = comparison["files"]
        if not isinstance(files, list):
            raise ValueError
        if len(files) >= _COMPARE_FILE_LIMIT:
            return None
        paths = set()
        for entry in files:
            for key in ("filename", "previous_filename"):
                value = entry.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise ValueError
                    paths.add(value)
        return frozenset(paths)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise GitHubError("Invalid GitHub compare response") from None


def scope_to(pull, paths):
    """Keep only the PR files whose current or previous path changed since the last review."""
    return replace(pull, files=tuple(f for f in pull.files if f.path in paths or f.previous_path in paths))


def finding_fingerprint(issue, files):
    """Stable identity for an inline finding across pushes: line numbers move, the anchored code does not."""
    text = next((x.text for f in files for x in f.lines
                 if (x.path, x.side, x.number) == (issue["path"], issue["side"], issue["line"])), None)
    code = " ".join((text or "").split()).casefold()
    parts = [issue["path"], issue["side"], issue["category"], code]
    if sum(c.isalnum() for c in code) < 4:
        parts.append(str(issue["line"]))
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]


def posted_fingerprints(api, pull, publisher):
    seen = set()
    for page in range(1, 31):
        comments = api.request(f"{pull.endpoint}/comments?per_page=100&page={page}")
        if not isinstance(comments, list):
            raise GitHubError("Invalid GitHub review comment list")
        for item in comments:
            if (item.get("user") or {}).get("login", "").casefold() == publisher.casefold():
                seen.update(_FINGERPRINT.findall(item.get("body") or ""))
        if len(comments) < 100:
            return seen
    raise GitHubError("Too many review comments to deduplicate safely")


def recent_comments(api, repo, days, *, now=None):
    """Review comments on every PR of the repository updated in the last `days` days, newest first (at most 1000)."""
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def read(page):
        comments = api.request(f"/repos/{repo}/pulls/comments?sort=created&direction=desc&since={since}"
                               f"&per_page=100&page={page}")
        if not isinstance(comments, list):
            raise GitHubError("Invalid GitHub review comment list")
        return comments
    pages = [read(1)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        # One page after another would hold the review of a busy repository for many seconds.
        for more in (range(2, 6), range(6, 11)):
            if all(len(page) == 100 for page in pages):
                pages += pool.map(read, more)
    last = next((number for number, page in enumerate(pages) if len(page) < 100), len(pages))
    return [comment for page in pages[:last + 1] for comment in page]


def can_write(api, repo, login):
    try:
        return api.request(f"/repos/{repo}/collaborators/{login}/permission").get("permission") in ("admin", "write")
    except GitHubError as exc:
        # The account is gone or has no access.
        if exc.status == 404:
            return False
        raise


def _require_formal_review(pull, report, config, scope):
    if not pull.diff_base or pull.target is None:
        raise PublicationWithheld("A formal review requires a pinned GitHub diff")
    if pull.target.draft is not False:
        raise PublicationWithheld("The PR is a draft or its draft status could not be verified")
    if pull.target.head_repo is None:
        raise PublicationWithheld("Could not verify the PR head repository")
    if scope != "primary":
        raise PublicationWithheld("A formal review requires primary publication scope")
    if report.get("skipped"):
        raise PublicationWithheld("The review was skipped")
    if report.get("mode") == "static":
        raise PublicationWithheld("A static-only review cannot submit a formal verdict")
    verification = report.get("verification") or {}
    # With review.approval.require_verifier false, a single model may decide; a configured verifier still must run.
    single = config.approval is not None and not config.approval.require_verifier and not config.verify_with
    if not single and (not config.verify_with or verification.get("reviewer") != config.verify_with):
        raise PublicationWithheld("A formal review requires a second reviewer (review.verify_with)")
    if config.same_model_verifier() and (config.approval is None or config.approval.require_verifier):
        raise PublicationWithheld("A formal review requires a different model in review.verify_with, "
                                  "or review.approval.require_verifier false")
    coverage = report["coverage"]
    # With review.approval, files left out by the project's include/exclude/skip_files policy do not block the verdict:
    # the score covers what the project chose to review. Partial or unreadable diffs still do.
    excluded = (coverage["excluded_files"] or coverage.get("skipped_files")) and config.approval is None
    if coverage["partial"] or excluded or coverage["unreviewable_files"]:
        raise PublicationWithheld("Diff coverage is incomplete, excluded, or unavailable")
    primary = report["models"].get(config.primary)
    # With review.reuse_unchanged every file may already have its result, and full coverage was checked above.
    if not primary or not primary["requests"] and not coverage.get("reused_files"):
        raise PublicationWithheld("No primary model batches were reviewed")
    if primary["requests"] != coverage["batches"]:
        raise PublicationWithheld("The primary reviewer did not cover every diff batch")
    if any(stats["failed_requests"] for stats in report["models"].values()):
        raise PublicationWithheld("A model review request failed")
    if primary["rejected"]:
        raise PublicationWithheld("Some primary findings were rejected because their evidence could not be validated")
    if single:
        return
    if primary["filtered"] and "escalated_ids" not in verification:
        raise PublicationWithheld("Filtered findings require a formal review before a verdict")
    if verification["failed_requests"]:
        raise PublicationWithheld("A verification request failed")
    if verification["withheld"]:
        raise PublicationWithheld("Some findings exceeded the verification cap")
    if verification["checked"] < len(report["candidates"][config.primary]):
        raise PublicationWithheld("Some primary findings were not verified")


def publish(api, pull, report, config, *, publisher=None, scope="primary", review_mode="comment",
            skip_empty=False, state=None):
    """`state` is the hidden line that lets the next review keep results (reuse.Memory)."""
    if review_mode not in REVIEW_MODES:
        raise GitHubError("Invalid GitHub review mode")
    formal = review_mode == "approve-reject"
    if report.get("private_context"):
        raise GitHubError("Private linked context cannot be published to GitHub")
    if formal:
        _require_formal_review(pull, report, config, scope)
    elif (report.get("verification") or {}).get("failed_requests"):
        raise GitHubError("An incomplete second review cannot be published")
    findings = publication_findings(report, scope)
    scored = formal and config.approval is not None
    approval = report.get("approval") if scored else None
    if scored:
        if not approval:
            raise PublicationWithheld("The approval score was not computed")
        if "threads_unavailable" in approval["reasons"]:
            raise PublicationWithheld("Earlier review threads could not be read, so they cannot count as addressed")
        event = approval["event"]
    else:
        event = ("REQUEST_CHANGES" if findings else "APPROVE") if formal else "COMMENT"
    if event == "APPROVE" and unresolved_serious(report["candidates"][config.primary], report.get("verification")):
        raise PublicationWithheld(UNCONFIRMED)
    disposition = f" ({event})" if formal else ""
    _verify(api, pull)
    publisher = review_publisher(api, publisher)
    if already_reviewed(api, pull, publisher, event=event):
        return "already-posted" + disposition
    repeated = 0
    if not formal:
        # A verdict must stand on its own; comment reviews only add what is new.
        seen = posted_fingerprints(api, pull, publisher)
        fresh = [i for i in findings if finding_fingerprint(i, pull.files) not in seen]
        repeated, findings = len(findings) - len(fresh), fresh
        if skip_empty and not findings:
            return "skipped because every finding was already posted"
    known = {(x.path, x.side, x.number): x for file in pull.files for x in file.lines if x.changed}
    approved = set((report.get("verification") or {}).get("approved_replacement_ids", ()))
    comments, suggested = [], set()
    for issue in findings[:config.max_comments]:
        key = (issue["path"], issue["side"], issue["line"])
        line = known.get(key)
        if not line:
            continue
        body = comment(issue, language=config.language, compact=formal)
        if (config.github_suggestions and key not in suggested and issue["id"] in approved
                and safe_replacement(line, issue.get("replacement"))):
            body += f"\n\n```suggestion\n{issue['replacement']}\n```"
            suggested.add(key)
        body += f"\n\n<!-- codemurphy-finding:{finding_fingerprint(issue, pull.files)} -->"
        comments.append({"path": line.path, "line": line.number, "side": line.side, "body": body})
    if event == "REQUEST_CHANGES" and not comments and not (approval and "threads" in approval["reasons"]):
        raise PublicationWithheld("Requesting changes requires a confirmed finding that can be posted inline")
    body = (verdict_summary(report, len(findings), len(comments)) if formal else
            markdown(report, summary=True, issues=findings))
    if not formal and len(findings) > len(comments):
        body += f"\nPosted {len(comments)} of {len(findings)} findings inline (comment cap or unavailable anchor).\n"
    if repeated:
        body += f"\nOmitted {repeated} finding(s) already posted in an earlier review.\n"
    latest = _verify(api, pull)
    if event == "APPROVE":
        author = (latest.get("user") or {}).get("login")
        if not isinstance(author, str) or not author:
            raise PublicationWithheld("Could not verify the PR author's identity")
        if author.casefold() == publisher.casefold():
            raise PublicationWithheld("GitHub does not allow approving your own pull request; use a separate reviewer")
    body = _with_state(body + "\n" + pull.marker, state)
    try:
        api.request(f"{pull.endpoint}/reviews", {"event": event, "commit_id": pull.head,
                                                "body": body, "comments": comments})
    except GitHubError as exc:
        if formal and exc.status in (403, 422):
            hint = "Check the review token and repository permissions."
            if event == "APPROVE":
                hint += " GitHub also requires an approver other than the PR author."
            raise GitHubError(f"GitHub declined {event} (HTTP {exc.status}). {hint}", exc.status) from None
        raise
    return "posted" + disposition


def _with_state(body, state):
    """`body` with the hidden line at the end, unless it makes the text too long to post."""
    return f"{body}\n{state}" if state and len(body) + len(state) < _BODY_LIMIT else body


def _find_notice(api, pull, publisher):
    """The publisher's own "not reviewed" comment on the PR conversation, or None."""
    for page in range(1, 11):
        comments = api.request(f"/repos/{pull.repo}/issues/{pull.number}/comments?per_page=100&page={page}")
        if not isinstance(comments, list):
            raise GitHubError("Invalid GitHub comment list")
        for item in comments:
            if ((item.get("user") or {}).get("login", "").casefold() == publisher.casefold()
                    and _NOTICE in (item.get("body") or "").splitlines()):
                return item
        if len(comments) < 100:
            return None
    raise GitHubError("Too many comments to find the earlier notice")


def own_texts(api, pull, publisher):
    """The bodies of the publisher's reviews on this PR, oldest first, and of its notice: where an earlier state is."""
    texts = []
    for page in range(1, 11):
        reviews = api.request(f"{pull.endpoint}/reviews?per_page=100&page={page}")
        if not isinstance(reviews, list):
            raise GitHubError("Invalid GitHub review list")
        texts += [review.get("body") or "" for review in reviews
                  if (review.get("user") or {}).get("login", "").casefold() == publisher.casefold()]
        if len(reviews) < 100:
            notice = _find_notice(api, pull, publisher)
            return texts + ([notice["body"]] if notice else [])
    raise GitHubError("Too many existing reviews to find the earlier results")


def _edit_notice(api, pull, item, body):
    if item.get("body") != body:
        api.request(f"/repos/{pull.repo}/issues/comments/{item['id']}", {"body": body}, method="PATCH")


def post_notice(api, pull, reasons, *, publisher=None, language="English", run_url=None, findings=0, state=None):
    """Say on the PR that this head got no review. One comment per PR, edited on later pushes.

    `state` as in `publish`: what was reviewed before the run ended without a verdict is not reviewed again.
    """
    _verify(api, pull)
    publisher = review_publisher(api, publisher)
    if last_reviewed_head(api, pull, publisher) == pull.head:
        # A repeated run on a commit that already has its review: that one stands.
        return
    body = notice(pull.head, reasons, language=language, run_url=run_url, findings=findings) + "\n" + _NOTICE
    existing = _find_notice(api, pull, publisher)
    # A run that never got to the models has nothing new to say about the files.
    earlier = ((existing or {}).get("body") or "").splitlines()
    body = _with_state(body, state or next((line for line in earlier if line.startswith(reuse.PREFIX)), None))
    if existing is None:
        api.request(f"/repos/{pull.repo}/issues/{pull.number}/comments", {"body": body})
    else:
        _edit_notice(api, pull, existing, body)


def clear_notice(api, pull, *, publisher=None, language="English"):
    """After a published review, an earlier "not reviewed" comment must not look current."""
    existing = _find_notice(api, pull, review_publisher(api, publisher))
    if existing is not None:
        _edit_notice(api, pull, existing, notice_done(pull.head, language=language) + "\n" + _NOTICE)
