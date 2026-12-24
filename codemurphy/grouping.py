"""Order the files of a change so that the ones that explain each other reach the reviewer together.

The idea (review related files as one unit) follows alibaba/open-code-review; the evidence used here is local:
a test beside its subject, a moved file, and a changed line that names another changed file.
"""
from pathlib import PurePosixPath
import re

MAX_GROUP_FILES = 10
# Names that say what kind of file it is, not what it is about.
_GENERIC = frozenset({"index", "main", "mod", "lib", "types", "type", "utils", "util", "helpers", "constants",
                      "config", "readme", "page", "layout", "route", "styles", "conftest", "setup", "app"})
_AFFIX = re.compile(r"^(?:test_)|(?:[._-](?:test|tests|spec|stories|e2e|int|unit|snap|module|d))+$")
_IMPORT = re.compile(r"\b(?:import|from|require|include|use|mod|source|extends|uses)\b")
_WORD = re.compile(r"[A-Za-z0-9_-]+")
_NAME = re.compile(r"[A-Za-z_$][\w$]{3,}")
# A declaration that starts its line, so that other files may use the name.
_DECLARED = re.compile(
    r"(?:(?:export|default|declare|async|public|internal|static|final|abstract|sealed|open|data|unsafe|pub(?:\([a-z]+\))?)\s+)*"
    r"(?:def|class|function\*?|const|let|var|val|type|interface|enum|fn|fun|func|struct|trait|protocol|record|object)\s+"
    r"(?:\([^)]*\)\s*)?" + f"({_NAME.pattern})")


def subject(path):
    """What a file is about: `cart.test.ts`, `test_cart.py` and `cart.ts` are all about `cart`."""
    name = PurePosixPath(path).name
    stem = name.rsplit(".", 1)[0] if "." in name.lstrip(".") else name
    return _AFFIX.sub("", _AFFIX.sub("", stem)).casefold()


def _near(a, b):
    """Same directory, or one directory inside the other (`cart/__tests__` and `cart`)."""
    a, b = PurePosixPath(a).parent, PurePosixPath(b).parent
    return a == b or a == b.parent or b == a.parent


def _imported(file):
    """The words of the lines of a diff that load something."""
    return {word.casefold() for line in file.lines if _IMPORT.search(line.text) for word in _WORD.findall(line.text)}


def dependents(files, changed):
    """The `files` that test, import or use something declared in the `changed` ones, as far as their diffs show."""
    by_subject = {}
    for file in changed:
        by_subject.setdefault(subject(file.path), []).append(file.path)
    # An unchanged declaration counts too: the change may be in its body.
    declared = {match[1] for file in changed for line in file.lines if (match := _DECLARED.match(line.text))}

    def depends(file):
        name = subject(file.path)
        if any(name not in _GENERIC or _near(file.path, path) for path in by_subject.get(name, ())):
            return True
        return (not (by_subject.keys() - _GENERIC - {name}).isdisjoint(_imported(file)) or
                any(not declared.isdisjoint(_NAME.findall(line.text)) for line in file.lines))
    return [file for file in files if depends(file)]


def related_groups(files):
    """Groups of related patches, each and all in the original file order; a file with no relation is alone."""
    parent = list(range(len(files)))
    size = [1] * len(files)

    def find(i):
        while parent[i] != i:
            i = parent[i] = parent[parent[i]]
        return i

    def join(i, j):
        i, j = find(i), find(j)
        if i != j and size[i] + size[j] <= MAX_GROUP_FILES:
            i, j = min(i, j), max(i, j)
            parent[j] = i
            size[i] += size[j]

    subjects = [subject(file.path) for file in files]
    by_subject = {}
    for i, name in enumerate(subjects):
        by_subject.setdefault(name, []).append(i)
    # A test and its subject first, so weaker evidence cannot fill the group before them.
    for name, members in by_subject.items():
        for position, i in enumerate(members):
            for j in members[position + 1:]:
                if name not in _GENERIC or _near(files[i].path, files[j].path):
                    join(i, j)
    # Then imports: a line of the diff that loads something named like exactly one other changed subject.
    for i, file in enumerate(files):
        for name in sorted(_imported(file) - _GENERIC - {subjects[i]}):
            targets = by_subject.get(name, ())
            if targets and len({PurePosixPath(files[j].path).parent for j in targets}) <= 2:
                for j in targets:
                    join(i, j)
    groups = {}
    for i, file in enumerate(files):
        groups.setdefault(find(i), []).append(file)
    return [groups[root] for root in sorted(groups)]
