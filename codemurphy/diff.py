"""Turn unified patches into bounded, verifiable review input."""
from dataclasses import dataclass, replace
from itertools import groupby
import json
import re

from .config import Config
from .grouping import related_groups
from .redact import Scrubber, redact

_HUNK = re.compile(r"^@@ -(\d{1,9})(?:,(\d{1,9}))? \+(\d{1,9})(?:,(\d{1,9}))? @@")
_ESC = re.compile(rb'\\([0-7]{3}|.)')
_ESCAPE = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b'"': b'"', b"\\": b"\\"}


@dataclass(frozen=True)
class Line:
    path: str
    side: str
    number: int
    kind: str
    text: str
    secret: bool = False
    base_number: int | None = None

    @property
    def changed(self):
        return self.kind != " "

    def row(self, *, compact=False):
        """`compact` leaves out the path, said once for the file, and the side, which the kind already tells."""
        row = [self.path, self.side, self.number, self.kind, self.text]
        return row[2:] if compact else row


@dataclass(frozen=True)
class Patch:
    path: str
    lines: tuple[Line, ...]
    expected: int
    incomplete: bool
    missing: bool
    previous_path: str | None = None


def parse_patch(path, patch, expected=None, previous_path=None):
    lines = []
    left, right = Scrubber(), Scrubber()
    old = new = remaining_old = remaining_new = 0
    active = incomplete = False
    for raw in (patch or "").split("\n"):
        h = _HUNK.match(raw)
        if h:
            incomplete |= bool(remaining_old or remaining_new)
            old, new = int(h[1]), int(h[3])
            remaining_old = int(h[2]) if h[2] is not None else 1
            remaining_new = int(h[4]) if h[4] is not None else 1
            # A zero-length old range is numbered after its preceding line.
            if not remaining_old:
                old += 1
            active = True
            continue
        kind = raw[:1]
        if not active or not kind or kind == "\\":
            continue
        if kind not in ("+", "-", " "):
            incomplete = True
            active = False
            continue
        take_old, take_new = kind != "+", kind != "-"
        if take_old and remaining_old <= 0 or take_new and remaining_new <= 0:
            incomplete = True
            active = False
            continue
        value = raw[1:].rstrip("\r")
        a = left.line(value) if take_old else (value, False)
        b = right.line(value) if take_new else (value, False)
        clean = a[0] if a[0] != value else b[0]
        side = "RIGHT" if take_new else "LEFT"
        lines.append(Line(path, side, new if take_new else old, kind, clean, a[1] or b[1],
                          old if take_old else old - 1))
        if take_old:
            old += 1
            remaining_old -= 1
        if take_new:
            new += 1
            remaining_new -= 1
    count = sum(line.changed for line in lines)
    incomplete |= bool(remaining_old or remaining_new) or expected is not None and expected != count
    return Patch(path, tuple(lines), max(count, expected or 0), incomplete, not lines, previous_path)


def _unquote(path):
    if path.startswith('"') and path.endswith('"'):
        def sub(match):
            code = match[1]
            return bytes([int(code, 8)]) if len(code) == 3 and int(code, 8) < 256 else _ESCAPE.get(code, code)
        return _ESC.sub(sub, path[1:-1].encode()).decode("utf-8", "surrogateescape")
    return path


def from_unified(diff):
    """Parse Git-generated patches; files with no text hunks remain visible as skipped."""
    files, header, hunk = [], [], []
    def finish():
        if not header:
            return
        paths = {}
        old_name = new_name = None
        for raw in header:
            if raw.startswith(("--- ", "+++ ")):
                paths[raw[:3]] = _unquote(raw[4:].rstrip("\t"))
            elif raw.startswith(("rename from ", "copy from ")):
                old_name = _unquote(raw.split(" ", 2)[2])
            elif raw.startswith(("rename to ", "copy to ")):
                new_name = _unquote(raw.split(" ", 2)[2])
        path = paths.get("+++", "")
        if path in ("", "/dev/null"):
            path = paths.get("---", "")
        if not path:
            # Binary and mode-only patches can have only a diff header.
            pair = header[0][len("diff --git "):]
            index = next((i for i, c in enumerate(pair) if c == " " and
                          _unquote(pair[:i]).removeprefix("a/") ==
                          _unquote(pair[i+1:]).removeprefix("b/")), -1)
            if index >= 0:
                path = _unquote(pair[index+1:])
        destination = new_name or (path[2:] if path.startswith(("a/", "b/")) else path)
        old = old_name or paths.get("---", "").removeprefix("a/")
        if destination:
            previous = old if old not in ("", "/dev/null", destination) else None
            files.append(parse_patch(destination, "\n".join(hunk), previous_path=previous))

    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            finish()
            header, hunk = [line], []
        elif header:
            (hunk if hunk or line.startswith("@@ ") else header).append(line)
    finish()
    return files


def _excluded(file, config: Config):
    names = [file.path, file.previous_path] if file.previous_path is not None else [file.path]
    return any(config.excluded(path) or redact(path) != path for path in names)


def scan_lines(files, config: Config):
    """Every line of every eligible file, with no model budget applied.

    Deterministic checks must see the whole diff: a credential in a line that
    the model budget left out, or in a line too long for one batch, is still a
    credential.
    """
    return tuple(line for file in files if not _excluded(file, config) for line in file.lines)


def reviewable(files, config: Config):
    """The files the models review and, by kind, those review.skip_files leaves out; excluded files are in neither."""
    kinds = {}
    for file in files:
        if _excluded(file, config):
            continue
        kind = config.skipped(file.path)
        if file.previous_path is not None and not config.skipped(file.previous_path):
            kind = None  # Source code turned into something else is a change to the source code.
        kinds.setdefault(kind, []).append(file)
    # Tests are left out as part of a larger change. When they are the change, they are what there is to review.
    return kinds.pop(None, None) or kinds.pop("tests", []), kinds


def eligible_changes(files, config: Config):
    """Changed lines in the files the project chose to review; excluded lockfiles or snapshots do not count."""
    return sum(file.expected for file in reviewable(files, config)[0])


def scan_coverage(files, config: Config):
    """Coverage of a deterministic scan, which has no batch or size budget."""
    eligible = [file for file in files if not _excluded(file, config)]
    total = sum(file.expected for file in eligible)
    scanned = sum(line.changed for file in eligible for line in file.lines)
    truncated = sum(file.incomplete for file in eligible)
    return {"files": len(files), "excluded_files": len(files) - len(eligible),
            "unreviewable_files": sum(file.missing for file in eligible),
            "incomplete_patches": truncated, "eligible_lines": total, "reviewed_lines": scanned,
            "omitted_lines": max(0, total - scanned), "batches": 0,
            "partial": scanned != total or bool(truncated)}


def _characters(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))) + 1


def _cost(line, config):
    """What a line adds to a request, in characters."""
    anchored = config.anchored_evidence and (line.changed or not config.compact_diff)
    return _characters(line.row(compact=config.compact_diff)) + (10 if anchored else 0)


def _diff_blocks(lines, config):
    """Keep consecutive removals and their replacements in one request when they fit."""
    for changed, group in groupby(lines, key=lambda line: line.changed):
        if not changed:
            for line in group:
                yield (line,), _cost(line, config)
            continue
        block = tuple(group)
        costs = [_cost(line, config) for line in block]
        total = sum(costs)
        if total <= config.chunk_chars and block[0].kind == "-" and block[-1].kind == "+":
            yield block, total
        else:
            for line, size in zip(block, costs, strict=True):
                yield (line,), size


def _fill(groups, config, *, whole):
    """Pack groups of files into batches; `whole` starts a new batch rather than split what fits in one."""
    batches, batch = [], []
    spent = size = reviewed = 0

    def flush():
        nonlocal size, batch
        if any(x.changed for x in batch):
            batches.append(tuple(batch))
        batch, size = [], 0

    for group in groups:
        blocks = [list(_diff_blocks(file.lines, config)) for file in group]
        # With compact_diff a batch names each of its files once, before the rows.
        names = [_characters({"path": file.path, "rows": []}) if config.compact_diff else 0 for file in group]
        costs = [name + sum(cost for _, cost in rows) for name, rows in zip(names, blocks, strict=True)]
        if whole and size and size + sum(costs) > config.chunk_chars >= sum(costs):
            flush()
        for rows, total, name in zip(blocks, costs, names, strict=True):
            if whole and size and size + total > config.chunk_chars >= total:
                flush()
            for block, rows_cost in rows:
                cost = rows_cost + (0 if batch and batch[-1].path == block[0].path else name)
                full = size + cost > config.chunk_chars
                if full:
                    cost = rows_cost + name
                if cost > config.chunk_chars or spent + cost > config.max_diff_chars:
                    continue
                if full:
                    flush()
                if len(batches) >= config.max_batches:
                    break
                # Don't let unchanged context alone exhaust the whole diff budget.
                if not block[0].changed and config.max_diff_chars - spent < config.chunk_chars // 3:
                    continue
                batch.extend(block)
                spent += cost
                size += cost
                if block[0].changed:
                    reviewed += len(block)
    flush()
    return batches, reviewed


def _fit(files, config):
    """The batches of these files, the changed lines they cover, and the configuration with the size they needed.

    A crowded request finds less than a small one, so batches only grow when that makes the difference between a complete
    review and one that needs more than max_batches, step by step and within max_diff_chars.
    """
    expected = sum(file.expected for file in files)
    batches, reviewed = _fill([files], config, whole=False)
    larger = config
    while reviewed < expected and larger.chunk_chars * 5 // 4 * config.max_batches <= 1.5 * config.max_diff_chars:
        larger = replace(larger, chunk_chars=larger.chunk_chars * 5 // 4)
        candidate, covered = _fill([files], larger, whole=False)
        if covered == expected:
            return candidate, covered, larger
    return batches, reviewed, config


def halves(batch, config):
    """Cut a batch in two near its middle, where it hurts the reading least; None when only one part has changes."""
    changed = [position for position, line in enumerate(batch) if line.changed]
    if len(changed) < 2:
        return None
    total = sum(_cost(line, config) for line in batch)
    done = sum(_cost(line, config) for line in batch[:changed[0]])
    cuts = []
    for position in range(changed[0] + 1, changed[-1] + 1):
        before, after = batch[position - 1], batch[position]
        done += _cost(before, config)
        off_center = abs(done / total - .5)
        # Best between files, then beside unchanged code, then after a blank line; never between a line and its replacement.
        kind = (0 if before.path != after.path else 1 if not (before.changed and after.changed) else
                4 if (before.kind, after.kind) == ("-", "+") else 2 if not before.text.strip() else 3)
        cuts.append((off_center > .25, kind, off_center, position))
    position = min(cuts)[-1]
    return batch[:position], batch[position:]


def make_batches(files, config: Config, kept=frozenset()):
    """The requests a change needs and what they cover. The paths in `kept` have the result of an earlier review."""
    eligible, skipped = reviewable(files, config)
    left_out = [file for kind in skipped.values() for file in kind]
    reused = [file for file in eligible if file.path in kept]
    pending = [file for file in eligible if file.path not in kept]
    batches, reviewed, sized = _fit(pending, config)
    if config.group_files:
        groups = related_groups(pending)
        # Keeping files whole can need more batches than allowed: never trade coverage for a better grouping.
        for whole in (False, True):
            candidate, covered = _fill(groups, sized, whole=whole)
            if covered >= reviewed:
                batches, reviewed = candidate, covered
    total = sum(file.expected for file in eligible)
    truncated = sum(file.incomplete for file in eligible)
    covered = reviewed + sum(file.expected for file in reused)
    return batches, {"files": len(files), "excluded_files": len(files) - len(eligible) - len(left_out),
                     "unreviewable_files": sum(file.missing for file in eligible),
                     "incomplete_patches": truncated, "eligible_lines": total, "reviewed_lines": reviewed,
                     "omitted_lines": max(0, total - covered), "batches": len(batches),
                     **({"batch_chars": sized.chunk_chars} if sized != config else {}),
                     "partial": covered != total or bool(truncated),
                     **({"reused_files": len(reused), "reused_lines": covered - reviewed} if reused else {}),
                     **({"skipped_files": {kind: len(group) for kind, group in sorted(skipped.items())},
                         "skipped_lines": sum(file.expected for file in left_out)} if left_out else {})}
