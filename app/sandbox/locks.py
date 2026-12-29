"""Per-Run admission for sandbox operations."""
from contextlib import contextmanager
from pathlib import PurePosixPath
from threading import Condition, get_ident


def directory_key(path):
    """Group each task tree together. Broad or ambiguous paths cover all trees."""
    parts = PurePosixPath(path or "/").parts
    if parts[:2] != ("/", "workspace") or ".." in parts or len(parts) < 3:
        return None
    if parts[2] == "subtasks":
        return parts[3] if len(parts) >= 4 else None
    return "/workspace/" + parts[2]


def conflicts(a, b):
    (left, write_left), (right, write_right) = a, b
    return (write_left or write_right) and (left is None or right is None or left == right)


class SandboxOperations:
    """Reserve capacity and directory access atomically, in order among conflicts."""

    def __init__(self):
        self.condition = Condition()
        self.active = {}
        self.waiting = []
        self.finished = False

    def _can_enter(self, ticket, limit):
        _, access = ticket
        if len(self.active) >= limit or any(conflicts(access, other) for other in self.active.values()):
            return False
        for earlier in self.waiting:
            if earlier is ticket:
                return True
            if conflicts(access, earlier[1]):
                return False
        return False

    @contextmanager
    def hold(self, *, limit=1, path=None, write=True):
        owner = get_ident()
        access = (directory_key(path), write)
        with self.condition:
            nested = owner in self.active
            if not nested:
                ticket = (owner, access)
                self.waiting.append(ticket)
                try:
                    while not self._can_enter(ticket, limit):
                        self.condition.wait()
                    self.active[owner] = access
                finally:
                    self.waiting.remove(ticket)
                    self.condition.notify_all()
        try:
            # BaseSandbox calls execute/upload inside its file algorithms.
            yield nested
        finally:
            if not nested:
                with self.condition:
                    del self.active[owner]
                    self.condition.notify_all()
