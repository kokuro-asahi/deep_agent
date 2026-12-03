"""Per-invocation child budgets, enforced before native tool dispatch."""

from typing import NotRequired

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain.agents.middleware.tool_call_limit import ToolCallLimitMiddleware, ToolCallLimitState
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage


class SubagentBudgetState(ToolCallLimitState):
    subagent_budget_blocked: NotRequired[int]


class SubagentToolBudgetMiddleware(AgentMiddleware):
    """Use LangChain's batch admission and keep counters outside message history.

    Graphs may be cached and invoked concurrently. All mutable counts live in
    invocation state, including across message summarization, never on self.
    """

    state_schema = SubagentBudgetState

    def __init__(self, limit):
        self.limit = limit
        self.limiter = ToolCallLimitMiddleware(run_limit=limit) if limit > 0 else None
        self.stopper = ToolCallLimitMiddleware(run_limit=limit, exit_behavior="end") if limit > 0 else None

    def before_agent(self, state, runtime):
        return {"run_tool_call_count": {}, "thread_tool_call_count": {}, "subagent_budget_blocked": 0}

    async def abefore_agent(self, state, runtime):
        return self.before_agent(state, runtime)

    def _request(self, request):
        if self.limit <= 0:
            return request
        used = request.state.get("thread_tool_call_count", {}).get("__all__", 0)
        remaining = max(0, self.limit - used)
        text = f"\n\n子任务工具预算：上限 {self.limit} 次，已使用 {used} 次，剩余 {remaining} 次。每个工具各计一次，失败也计入。"
        reserve = min(5, max(1, self.limit // 5))
        if remaining == 0:
            text += "预算已用尽，工具已关闭。仅根据现有结果汇报真实完成范围、文件、未完成项及续做建议；不要声称未自检的成果已完成。"
        elif remaining <= reserve:
            text += "已进入收尾阶段：停止扩展任务，优先保存成果和 progress.json，再给出交接说明；未自检单元保留在 remaining。"
        else:
            text += f"为自检、保存成果和 progress.json 预留至少 {reserve} 次；同轮并行调用也不能超过剩余额度。"
        system = request.system_message or SystemMessage(content="")
        overrides = {"system_message": system.model_copy(update={
            "content": [*system.content_blocks, {"type": "text", "text": text}],
        })}
        if remaining == 0:
            overrides.update(tools=[], tool_choice=None)
        return request.override(**overrides)

    def wrap_model_call(self, request, handler):
        return handler(self._request(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._request(request))

    @hook_config(can_jump_to=["end"])
    def after_model(self, state, runtime):
        if self.limiter is None:
            return None
        used = state.get("thread_tool_call_count", {}).get("__all__", 0)
        # A provider that ignores the final text-only request must not loop or
        # execute tools. Earlier overflowing batches still run admissible calls.
        limiter = self.stopper if used >= self.limit else self.limiter
        update = limiter.after_model(state, runtime)
        if update is None:
            return None
        blocked = 0
        messages = []
        for message in update.get("messages", []):
            if isinstance(message, ToolMessage):
                blocked += 1
                message = message.model_copy(update={
                    "content": "子任务工具预算已用尽，此调用未执行。请根据已有成果交接，不再调用工具。",
                    "additional_kwargs": {**message.additional_kwargs, "subagent_budget_blocked": True},
                })
            elif isinstance(message, AIMessage):
                message = message.model_copy(update={"content": "子任务工具预算已用尽；超额调用未执行，请核对已保存成果后续做。"})
            messages.append(message)
        if blocked:
            update["messages"] = messages
            update["subagent_budget_blocked"] = state.get("subagent_budget_blocked", 0) + blocked
        return update

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state, runtime):
        return self.after_model(state, runtime)
