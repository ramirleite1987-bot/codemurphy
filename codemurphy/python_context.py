"""Find plausible Python dependencies in explicitly allowed base files without importing them."""
import ast
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import re


@dataclass(frozen=True)
class Symbol:
    name: str
    start: int
    end: int
    definition: bool


def symbols(text):
    # Without receiver type information a method name alone is too ambiguous.
    tree = ast.parse(text)
    result = [Symbol(node.name, node.lineno, node.end_lineno, True) for node in tree.body
              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            result.append(Symbol(node.func.id, node.lineno, node.end_lineno, False))
    return tuple(result)


_FUNCTION = re.compile(r"^(?:async\s+def|def|class)\s+(\w+)")
_CALL = re.compile(r"(?<![.\w])([a-zA-Z_]\w*)\s*\(")


def related_windows(sources, batch):
    """Match changed calls to definitions and changed definitions to callers, across files."""
    calls, definitions, positions = defaultdict(set), defaultdict(set), defaultdict(list)
    for line in batch:
        path = line.path
        if (not line.changed or not line.text.strip() or not path.endswith(".py")
                or "*" in path or "?" in path):
            continue
        if line.base_number is not None:
            positions[path].append(line.base_number)
        if line.text.lstrip().startswith("#"):
            continue
        declaration = _FUNCTION.match(line.text)
        if declaration:
            definitions[declaration[1]].add(path)
        if _FUNCTION.match(line.text.lstrip()):
            continue
        for name in _CALL.findall(line.text):
            calls[name].add(path)

    # A body-only change still affects callers of the enclosing function in the base.
    counts = Counter(symbol.name for ref in sources for symbol in ref.python_symbols if symbol.definition)
    for ref in sources:
        numbers = sorted(positions.get(ref.path, ()))
        if not numbers:
            continue
        for symbol in ref.python_symbols:
            if symbol.definition:
                pos = bisect_left(numbers, symbol.start)
                if pos < len(numbers) and numbers[pos] <= symbol.end:
                    definitions[symbol.name].add(ref.path)

    for ref in sources:
        best = None
        for symbol in ref.python_symbols:
            if counts[symbol.name] > 1:
                continue
            targets = calls if symbol.definition else definitions
            paths = targets.get(symbol.name)
            if not paths or paths == {ref.path}:
                continue
            priority = (0 if symbol.definition else 1, symbol.start)
            if best is None or priority < best[0]:
                best = priority, symbol, paths
        if not best:
            continue
        (rank, _), match, paths = best
        start = match.start if match.definition else max(1, match.start - 4)
        end = min(start + 19, match.end + (0 if match.definition else 4))
        text = "\n".join(ref.text.split("\n")[start - 1:end])
        yield rank, replace(ref, text=text, start_line=start, python_symbols=None,
                            applies_to=tuple(sorted(paths - {ref.path})))
