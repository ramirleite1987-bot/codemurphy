"""Compare the code a model quotes with the real line.

A model that read the right line often copies it with small differences: other spaces, the marker of the diff, a quote
still escaped, several lines at once, or a long line cut short. Those are no reason to lose a finding, or a verdict.
"""
import re

NO, PART, WHOLE = range(3)
# Letters, digits and underscores that a line needs to be told from others, and that a fragment needs to stand for its line.
MIN_LINE, _MIN_PART = 3, 8
_SPACES = re.compile(r"\s+")
_ESCAPED = re.compile(r"\\([\"'`])")
_NUMBERED = re.compile(r"\A[ +-]?\d+\s*\|\s*")
_MARKED = re.compile(r"\A[+-]\s*")
_CUT = re.compile(r"\A(?:\.{3}|…)\s*|\s*(?:\.{3}|…)\Z")
# A line that only says something to people; "#include", "#name" and "*ptr" are code.
_COMMENT = re.compile(r"//|/\*|\*(?=[\s/]|\Z)|#(?=[\s#!]|\Z)|--(?=\s|\Z)|<!--")


def _plain(text):
    return _SPACES.sub(" ", _ESCAPED.sub(r"\1", text)).strip()


def is_comment(text):
    return bool(_COMMENT.match(text.strip()))


def distinct(text):
    """Whether a line says something by itself: a brace or a keyword alone may be anywhere."""
    return len(re.findall(r"\w", text)) >= MIN_LINE


class Quote:
    def __init__(self, text):
        # Each line of the quote in the forms it may have in the file: as it is, and without the marks before the code.
        self._rows = []
        for row in text.splitlines() if isinstance(text, str) else ():
            code = _plain(row)
            bare = _NUMBERED.sub("", code)
            if forms := {code, bare, _MARKED.sub("", code), _MARKED.sub("", bare)} - {""}:
                self._rows.append(forms)
        self._forms = set().union(*self._rows)
        self._parts = [part for form in self._forms
                       if len(re.findall(r"\w", part := _CUT.sub("", form))) >= _MIN_PART]

    def fit(self, text):
        """How much of a line of code the quote has: WHOLE, a recognizable PART, or NO."""
        line = _plain(text)
        if line in self._forms:
            return WHOLE
        return PART if any(part in line for part in self._parts) else NO

    def find(self, lines, number):
        """The nearest to `number` of the `lines`, pairs of (number, text), that the quote copies whole.

        None when there is none, or when two are equally near. A quote of several lines is where its first one is.
        """
        lines = [(place, _plain(text)) for place, text in lines if distinct(text)]
        for forms in self._rows:
            near = sorted({(abs(place - number), place) for place, text in lines if text in forms})
            if near:
                return None if len(near) > 1 and near[0][0] == near[1][0] else near[0][1]
        return None
