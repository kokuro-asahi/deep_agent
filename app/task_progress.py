"""Bounded evidence for the current invocation. Graph snapshots contain no raw tool output."""

from collections import deque
from dataclasses import dataclass, field
from typing import NotRequired

from langchain.agents import AgentState


class ProgressState(AgentState):
    task_progress: NotRequired[dict]


def thresholds(value):
    try:
        levels = tuple(int(x) for x in value.split(","))
        if len(levels) == 4 and 0 < levels[0] < levels[1] < levels[2] < levels[3]:
            return levels
    except (ValueError, AttributeError):
        pass
    return (5, 8, 12, 20)


@dataclass
class TaskProgress:
    goal: str
    levels: tuple
    stalled: int = 0
    since_artifact: int = 0
    checked: dict = field(default_factory=dict)
    repair: dict = field(default_factory=dict)
    published: list = field(default_factory=list)
    files: dict = field(default_factory=dict)
    documents: dict = field(default_factory=dict)
    writing: dict = field(default_factory=dict)
    evidence: deque = field(default_factory=lambda: deque(maxlen=5))
    failures: deque = field(default_factory=lambda: deque(maxlen=3))
    seen: deque = field(default_factory=lambda: deque(maxlen=128))
    completed: set | None = None

    def record_file(self, path, *, artifact=True):
        if artifact:
            self.since_artifact = 0
        if self.checked and path.startswith(self.checked["directory"] + "/parts/"):
            self.checked.clear()
        if self.repair and path.startswith(self.repair["directory"] + "/parts/"):
            if self.repair.get("pages"):
                self.repair["modified"] = True
            else:
                self.repair.clear()
        self.files.pop(path, None)
        self.files[path] = None
        if len(self.files) > 5:
            self.files.pop(next(iter(self.files)))

    def sync_plan(self, todos):
        done = {t.get("content") for t in todos if t.get("status") == "completed"}
        if self.completed is None:
            self.completed = done
        elif done - self.completed:
            self.completed.update(done)
            self.stalled = 0

    def observe(self, name, key, useful, error, ref):
        self.stalled += 1
        self.since_artifact += 1
        if error:
            self.failures.append((name, ref))
        elif useful and key not in self.seen:
            self.seen.append(key)
            self.stalled = 0
            self.evidence.append((name, ref))

    def warning(self):
        messages = (
            "核对目标和已有证据，确认当前步骤是否仍有必要。",
            "重新评估策略，复用已有结果，改用能补齐缺口的方法。",
            "明确阻塞原因或切换方法，避免继续无效尝试。",
            "评估是否收尾。若无法继续，说明已完成项、阻塞和续做位置，不得虚报完成。",
        )
        level = sum(self.stalled >= limit for limit in self.levels)
        if not level:
            return ""
        return f"连续 {self.stalled} 次非轮询调用未检测到新进展。" + messages[level - 1]

    def snapshot(self, todos):
        self.sync_plan(todos)
        return {
            "goal": self.goal,
            "documents": dict(self.documents),
            "writing": dict(self.writing),
            "current": [str(t.get("content", ""))[:120] for t in todos if t.get("status") == "in_progress"][:3],
            "next": next((str(t.get("content", ""))[:120] for t in todos if t.get("status") == "pending"), None),
            "files": [p[-160:] for p in self.files],
            "evidence": list(self.evidence),
            "failures": list(self.failures),
            "calls_since_progress": self.stalled,
            "calls_since_artifact": self.since_artifact,
            "validation": dict(self.checked),
            "repair": dict(self.repair),
            "published": list(self.published),
        }
