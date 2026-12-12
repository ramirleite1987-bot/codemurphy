"""Pinned context with deterministic relevance and provenance."""
from dataclasses import dataclass, field, replace
import json
import re
from pathlib import Path

from .config import match_path
from .gitlocal import GitError, blob_at, commit_at
from .python_context import Symbol, related_windows, symbols
from .redact import redact

MAX_CONTEXT_BYTES = 32000
# An excerpt sends at most 40 lines, so the file it is cut from may be larger.
MAX_EXCERPT_SOURCE_BYTES = 1_000_000
MAX_PYTHON_BYTES = 128_000


@dataclass(frozen=True)
class Reference:
    id: str
    repo: str
    commit: str
    path: str
    text: str
    private: bool = False
    start_line: int = 1
    applies_to: tuple[str, ...] = ()
    python_symbols: tuple[Symbol, ...] | None = field(default=None, compare=False, repr=False)

    def payload(self, *, numbered=False):
        origin = {"id": self.id, "repo": self.repo, "commit": self.commit, "path": self.path}
        if self.applies_to:
            origin["applies_to"] = [redact(pattern) for pattern in self.applies_to]
        if numbered:
            return {**origin, "lines": list(enumerate(self.text.split("\n"), self.start_line))}
        return {**origin, "start_line": self.start_line, "text": self.text}


def reference(identifier, repo, commit, path, blob, private=False, limit=MAX_CONTEXT_BYTES):
    if b"\0" in blob or len(blob) > limit:
        raise GitError("Context must be bounded UTF-8 text")
    try:
        value = blob.decode("utf-8")
    except UnicodeError:
        raise GitError("Context must be UTF-8 text") from None
    return Reference(identifier, redact(repo), commit, redact(path), redact(value), private)


def project_excerpts(config, repo, base, read_blob):
    # Load and scrub one source at a time, preserving configured IDs and result order.
    refs, warnings, by_path = {}, {}, {}
    for i, excerpt in enumerate(config.excerpts, 1):
        by_path.setdefault(excerpt.path, []).append((i, excerpt))
    for path, entries in by_path.items():
        raw = read_blob(path)
        if raw is None:
            for i, _ in entries:
                warnings[i] = f"Project excerpt file unavailable at the base commit: {redact(path)} (excerpt {i})"
            continue
        ref = reference("project", repo, base, path, raw, limit=MAX_EXCERPT_SOURCE_BYTES)
        lines = ref.text.split("\n")
        for i, excerpt in entries:
            hits = (j for j, line in enumerate(lines) if excerpt.anchor in line)
            start = next(hits, None)
            if start is None or next(hits, None) is not None:
                warnings[i] = f"Project excerpt anchor missing or ambiguous: {ref.path} (excerpt {i})"
                continue
            refs[i] = replace(ref, id=f"project:excerpt:{i:02d}", start_line=start + 1,
                              text="\n".join(lines[start:start + excerpt.lines]), applies_to=excerpt.applies_to)
    return [refs[i] for i in sorted(refs)], [warnings[i] for i in sorted(warnings)]


def python_refs(config, repo, base, read_blob, files):
    refs, warnings = [], []
    if not config.python_files or not config.max_context_chars:
        return refs, warnings
    if files is not None and not any(f.path.endswith(".py") and f.lines and not config.excluded(f.path)
                                     and not (f.previous_path and config.excluded(f.previous_path)) for f in files):
        return refs, warnings
    for i, path in enumerate(config.python_files, 1):
        if config.excluded(path) or redact(path) != path:
            continue
        try:
            raw = read_blob(path, limit=MAX_PYTHON_BYTES)
            if raw is None:
                raise GitError("Unavailable Python source")
            ref = reference(f"project:python:{i:02d}", repo, base, path, raw, limit=MAX_PYTHON_BYTES)
            refs.append(replace(ref, python_symbols=symbols(ref.text)))
        except (GitError, SyntaxError, ValueError, RecursionError):
            warnings.append(f"Python context unavailable, oversized or invalid at base commit: {redact(path)}")
    return refs, warnings


def local_refs(config, root, base, remote=None, *, files=None):
    refs, warnings = [], []
    for i, path in enumerate(config.files, 1):
        try:
            refs.append(reference(f"project:{i}", "project", base, path, blob_at(root, base, path)))
        except GitError:
            warnings.append(f"Project context unavailable or over {MAX_CONTEXT_BYTES} bytes: {redact(path)}")
    def read_blob(path, limit=MAX_EXCERPT_SOURCE_BYTES):
        try:
            return blob_at(root, base, path, limit=limit)
        except GitError:
            return None
    excerpts, excerpt_warnings = project_excerpts(config, "project", base, read_blob)
    refs.extend(excerpts)
    warnings.extend(excerpt_warnings)
    sources, source_warnings = python_refs(config, "project", base, read_blob, files)
    refs.extend(sources)
    warnings.extend(source_warnings)
    for item in config.linked:
        if item.repo:
            if remote is None:
                raise GitError("Linked GitHub repositories require a GitHub context reader")
            refs.extend(remote.linked_refs(item))
            continue
        linked = (Path(root) / item.local).resolve()
        if commit_at(linked, item.commit) != item.commit:
            raise GitError(f"Linked context {item.id} is not a commit")
        for i, path in enumerate(item.files, 1):
            refs.append(reference(f"{item.id}:{i}", item.id, item.commit, path,
                                  blob_at(linked, item.commit, path), private=True))
    return refs, warnings


def _terms(text):
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return set(re.findall(r"[a-z0-9]{3,}", words.lower())) - {
        "return", "const", "function", "true", "false", "def", "null", "none", "var", "let",
        "self", "this", "the", "for", "and", "from", "with", "not", "class", "import"}


def _windows(ref):
    if ref.applies_to:
        yield ref
        return
    lines = ref.text.split("\n")
    for start in range(0, len(lines), 32):
        yield replace(ref, start_line=ref.start_line + start, text="\n".join(lines[start:start + 40]))


class ReferenceIndex:
    """Reuse window costs and terms within one review. Rank each batch independently."""

    def __init__(self, refs, budget, *, numbered=False):
        self.budget = budget
        self.numbered = numbered
        self._windows = []
        self._python = []
        self._costs = {}
        if not budget:
            return
        for ref in refs:
            if ref.python_symbols is not None:
                self._python.append(ref)
                continue
            path_terms = _terms(ref.path) if not ref.applies_to else None
            for window in _windows(ref):
                if len(window.text) > budget:
                    continue
                terms = _terms(window.text) if not ref.applies_to else None
                self._windows.append((window, path_terms, terms))

    def select(self, batch):
        if not self._windows and not self._python:
            return ()
        terms = _terms(" ".join(f"{line.path} {line.text}" for line in batch if line.changed))
        # A batch boundary can leave only unchanged context from another file.
        paths = {line.path for line in batch if line.changed and line.text.strip()}
        candidates = []
        for ref, path_terms, text_terms in self._windows:
            if ref.applies_to:
                if not any(match_path(path, pattern) for path in paths for pattern in ref.applies_to):
                    continue
                score = 0
            else:
                score = 3 * len(terms & path_terms) + len(terms & text_terms)
            key = (0 if ref.applies_to else 1, -score, ref.id, ref.start_line)
            candidates.append((key, ref))
        if self._python:
            for rank, ref in related_windows(self._python, batch):
                candidates.append(((2, rank, ref.id, ref.start_line), ref))
        picked, used, remaining = [], set(), self.budget
        automatic = 0
        for key, ref in sorted(candidates, key=lambda x: x[0]):
            if key[0] == 2 and automatic >= 3:
                break
            if ref.id in used or len(ref.text) > remaining:
                continue
            # Avoid serializing the other windows of an already selected source.
            if ref not in self._costs:
                self._costs[ref] = len(json.dumps(ref.payload(numbered=self.numbered), ensure_ascii=False,
                                                  separators=(",", ":"))) + 1
            cost = self._costs[ref]
            if cost > remaining:
                continue
            picked.append(ref)
            if key[0] == 2:
                automatic += 1
            used.add(ref.id)
            remaining -= cost
        return tuple(picked)


def select_refs(refs, batch, budget, *, numbered=False):
    return ReferenceIndex(refs, budget, numbered=numbered).select(batch)
