from collections.abc import Awaitable, Callable
from typing import Any, NotRequired

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse, ToolErrorMiddleware
from langchain_core.messages import RemoveMessage, SystemMessage
from langgraph.runtime import Runtime
import asyncio
from app.run_cancellation import check_cancelled, signal_cancellation
from app.tools import BochaUnavailableError


class BochaSearchErrorMiddleware(ToolErrorMiddleware):
    def __init__(self):
        super().__init__(lambda exc, _: str(exc) if isinstance(exc, BochaUnavailableError) else None,
                         tools=["bocha_search"])


class RunCancellationMiddleware(AgentMiddleware):
    """Check immediately before each model/tool dispatch, including sync tools."""

    def before_agent(self, state, runtime):
        check_cancelled()

    async def abefore_agent(self, state, runtime):
        return self.before_agent(state, runtime)

    def wrap_model_call(self, request, handler):
        check_cancelled()
        return handler(request)

    async def awrap_model_call(self, request, handler):
        check_cancelled()
        return await handler(request)

    def wrap_tool_call(self, request, handler):
        check_cancelled()
        return handler(request)

    async def awrap_tool_call(self, request, handler):
        check_cancelled()
        if getattr(request.tool, "coroutine", None) is not None:
            return await handler(request)
        # LangChain runs synchronous tools in executor threads. Keep ownership
        # until those threads return, even if their async wrapper is cancelled.
        task = asyncio.create_task(handler(request))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            signal_cancellation()
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
            if not task.cancelled():
                task.exception()
            raise


class RolePromptState(AgentState):
    role_system_message: NotRequired[SystemMessage]


class RolePromptMiddleware(AgentMiddleware):
    """Keep role instructions out of checkpointed conversation messages."""

    state_schema = RolePromptState

    def before_agent(self, state: RolePromptState, runtime: Runtime) -> dict[str, Any] | None:
        system_messages = [message for message in state["messages"] if message.type == "system"]
        if not system_messages:
            return None
        # Older checkpoints may contain a fresh role prompt after every turn.
        # Keep the latest instructions and remove only those system messages.
        return {
            "role_system_message": system_messages[-1],
            "messages": [RemoveMessage(id=message.id) for message in system_messages],
        }

    async def abefore_agent(self, state: RolePromptState, runtime: Runtime) -> dict[str, Any] | None:
        return self.before_agent(state, runtime)

    def _with_role_prompt(self, request: ModelRequest) -> ModelRequest:
        role_prompt = request.state.get("role_system_message")
        if role_prompt is None:
            return request
        if request.system_message is None:
            return request.override(system_message=role_prompt)
        # Preserve DeepAgents' tool/skill instructions and their content blocks,
        # but send exactly one system message at the beginning of the request.
        system_message = request.system_message.model_copy(
            update={
                "content": [
                    *role_prompt.content_blocks,
                    {"type": "text", "text": "\n\n"},
                    *request.system_message.content_blocks,
                ]
            }
        )
        return request.override(system_message=system_message)

    def wrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]
    ) -> ModelResponse:
        return handler(self._with_role_prompt(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        return await handler(self._with_role_prompt(request))
