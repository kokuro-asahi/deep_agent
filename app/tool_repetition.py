"""Per-invocation diagnostics. Emit aggregate counts, never paths, text or hashes."""

from collections import Counter, deque
from hashlib import sha256
from itertools import pairwise
from typing import NamedTuple


class Observation(NamedTuple):
    name: str
    signature: bytes
    edit: tuple[bytes, bytes, bytes] | None
    version: tuple[bytes, bytes] | None
    result: bytes | None
    gaps: bytes | None


def _digest(text):
    return sha256(text.encode("utf-8", errors="replace")).digest()


def _edit(args):
    values = [args.get(k) for k in ("file_path", "old_string", "new_string")]
    if not all(isinstance(v, str) for v in values) or values[1] == values[2]:
        return None
    return tuple(_digest(v) for v in values)


class FileVersions:
    """Replay successful writes locally. Never fetch extra data or assume an unknown base."""

    max_chars = 128 * 1024
    max_files = 4

    def __init__(self):
        self.files = {}

    def observe(self, name, args, error):
        if name == "execute":
            # Even a failed command can change files.
            self.files.clear()
            return None
        path = args.get("file_path")
        if not isinstance(path, str):
            return None
        key = _digest(path)
        if name == "read_file":
            return self.files[key][1] if key in self.files else None
        previous = self.files.pop(key, None)
        if error:
            return None
        if name == "write_file":
            text = args.get("content")
            if not isinstance(text, str) or len(text) > self.max_chars:
                return None
        elif previous and name in {"edit_file", "batch_edit_file"}:
            text = previous[0]
            edits = [args] if name == "edit_file" else args.get("edits")
            if not isinstance(edits, list) or not edits:
                return None
            for edit in edits:
                if not isinstance(edit, dict):
                    return None
                old, new = edit.get("old_string"), edit.get("new_string")
                if not isinstance(old, str) or not old or not isinstance(new, str):
                    return None
                count = text.count(old)
                if not count or (count > 1 and not edit.get("replace_all")):
                    return None
                if len(text) + count * (len(new) - len(old)) > self.max_chars:
                    return None
                text = text.replace(old, new)
        else:
            return None
        version = key, _digest(text)
        if len(self.files) >= self.max_files:
            self.files.pop(next(iter(self.files)))
        self.files[key] = text, version
        return version


def _version_stats(window):
    seen = set()
    last = {}
    returns = 0
    for item in window:
        if item.version is None:
            continue
        path, version = item.version
        if item.version in seen and last[path] != version:
            returns += 1
        seen.add(item.version)
        last[path] = version
    return {"known_versions": len(seen), "version_returns": returns}


class RepetitionMonitor:
    windows = ((12, 4), (40, 20))
    tools = {"read_file", "read_tool_result", "grep", "execute", "edit_file", "batch_edit_file", "write_file"}

    def __init__(self, record):
        self.record = record
        self.recent = deque(maxlen=max(size for size, _ in self.windows))
        self.versions = FileVersions()
        self.active = set()
        self.count = 0

    def observe(self, call, signature, error, progress, result_digest, unsaved):
        """Called under the guard lock in completion order, independently of summaries."""
        self.count += 1
        name, args = call["name"], call["args"]
        version = self.versions.observe(name, args, error)
        if error or name not in self.tools:
            self.recent.clear()
            self.active.clear()
            return
        edit = _edit(args) if name == "edit_file" else None
        missing = progress.checked.get("missing")
        gaps = _digest(repr(sorted(missing))) if missing is not None else None
        # The guard signature already includes the arguments AND the returned content.
        self.recent.append(Observation(name, signature, edit, version, result_digest, gaps))
        for size, limit in self.windows:
            if len(self.recent) < size:
                continue
            window = list(self.recent)[-size:]
            counts = Counter((item.signature, item.version, item.gaps) for item in window)
            if not (2 <= len(counts) <= limit and min(counts.values()) >= 2):
                self.active.discard(size)
                continue
            if size in self.active:
                continue
            self.active.add(size)
            reverse = sum(1 for a, b in pairwise(window)
                          if a.edit and b.edit == (a.edit[0], a.edit[2], a.edit[1]))
            self.record({
                "tool_call_id": call.get("id"), "window": size, "observed_calls": self.count,
                "distinct_calls": len(counts), "tools": dict(Counter(item.name for item in window)),
                "reverse_edits": reverse, "calls_since_progress": progress.stalled,
                "distinct_read_results": len({item.result for item in window if item.result is not None}),
                "missing_count": len(missing) if missing is not None else None,
                "unsaved_outputs": unsaved,
                "distinct_gap_sets": len({item.gaps for item in window if item.gaps is not None}),
                **_version_stats(window),
            })
