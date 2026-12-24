"""Keep the result of files that did not change since the last review of the same PR (review.reuse_unchanged).

Nothing is stored outside GitHub. Each review, or the notice that there was none, ends with a hidden line saying which
files were reviewed and had nothing to report. Files appear as keyed hashes and the line is signed, both with a key
derived from the model credential, so it tells a reader nothing and only CodeMurphy can write one.
"""
import base64
import hmac
import json
import re
from typing import NamedTuple

from . import __version__
from .config import match_path
from .grouping import dependents
from .review import config_fingerprint

PREFIX = "<!-- codemurphy-files:"
# The line is public: a short credential could be guessed from it.
MIN_SECRET = 20
_NAME, _CONTENT = 6, 12
_ENTRY = _NAME + _CONTENT + 1
_LINE = re.compile(PREFIX + rf"(\d{{1,12}}):([a-f0-9]{{40}}):((?:[A-Za-z0-9+/]{{{_ENTRY - 1}}}[01])*):([A-Za-z0-9+/]{{32}}) -->")


class Earlier(NamedTuple):
    """What an earlier review left: its commit and, by hashed path, the hashed content and whether it was clean."""
    head: str
    files: dict


class Memory:
    """Writes and reads the line of one PR, for one configuration and version: any other review starts from zero.

    A comment never counts for a verdict (`formal`), which also looks into serious findings of low confidence.
    """

    def __init__(self, secret, repo, number, config, refs=(), *, formal=False):
        if len(secret or "") < MIN_SECRET:
            raise ValueError(f"review.reuse_unchanged needs a model credential of {MIN_SECRET} characters or more")
        scope = [repo.casefold(), number, formal, config_fingerprint(config), __version__]
        self._key = hmac.digest(secret.encode(), json.dumps(scope).encode(), "sha256")
        # A file is judged with the project context that applies to it.
        self._refs = [(ref.applies_to, self._hash(32, ref.id, ref.path, ref.start_line, ref.text)) for ref in refs]

    def _hash(self, size, *parts):
        return base64.b64encode(hmac.digest(self._key, json.dumps(parts).encode(), "sha256")).decode()[:size]

    def _entry(self, file):
        context = [text for scope, text in self._refs if not scope or any(match_path(file.path, x) for x in scope)]
        return self._hash(_NAME, file.path), self._hash(_CONTENT, file.path, file.previous_path, context,
                                                        [line.row(compact=True) for line in file.lines])

    def write(self, head, files, clean, now):
        """The hidden line for `files`, those the models review; `clean` holds the paths with nothing left to look at."""
        clean = frozenset(clean)
        entries = "".join("".join(self._entry(file)) + str(int(file.path in clean)) for file in files)
        text = f"{int(now)}:{head}:{entries}"
        return f"{PREFIX}{text}:{self._hash(32, 'line', text)} -->"

    def read(self, bodies):
        """The newest line of this memory among the texts, or None."""
        newest = None
        for match in (_LINE.fullmatch(line) for body in bodies for line in body.splitlines()):
            if match and hmac.compare_digest(self._hash(32, "line", ":".join(match.group(1, 2, 3))), match[4]):
                if newest is None or int(match[1]) >= int(newest[1]):
                    newest = match
        if newest is None:
            return None
        rows = [newest[3][i:i + _ENTRY] for i in range(0, len(newest[3]), _ENTRY)]
        return Earlier(newest[2], {row[:_NAME]: (row[_NAME:-1], row[-1] == "1") for row in rows})

    def keep(self, files, earlier):
        """The paths whose earlier result stands and, when there are none, why.

        A file is reviewed again if it changed, had a finding, was not fully reviewed, or tests, imports or uses
        something of a file that changed. When a file left the PR, all are: nothing says which ones relied on it.
        """
        if earlier is None:
            return frozenset(), "there is no earlier result to keep"
        entries = {file.path: self._entry(file) for file in files}
        if earlier.files.keys() - {name for name, _ in entries.values()}:
            return frozenset(), "a file left the change since the last review"
        same, changed = [], []
        for file in files:
            name, content = entries[file.path]
            (same if earlier.files.get(name, ("",))[0] == content else changed).append(file)
        clean = [file for file in same if earlier.files[entries[file.path][0]][1]]
        kept = frozenset(file.path for file in clean) - {file.path for file in dependents(clean, changed)}
        return kept, None if kept else "each one changed, had something to report, or uses a file that changed"
