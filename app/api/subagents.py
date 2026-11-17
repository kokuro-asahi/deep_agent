from asyncio import to_thread

from fastapi import APIRouter, Depends

from app.auth import get_current_user
from app.business_store import business_store
from app.config import get_settings
from app.errors import raise_thread_not_found
from app.schemas import CurrentUser
from app.subagent_store import public_task, subagent_store
from app.subagents import SUBAGENTS


router = APIRouter(prefix="/v1", tags=["subagents"])


async def _thread(user_id, thread_id):
    thread = await to_thread(business_store.get_thread, user_id, thread_id)
    if not thread:
        raise_thread_not_found()
    return thread


@router.get("/subagents")
async def subagents(user: CurrentUser = Depends(get_current_user)):
    settings = get_settings()
    return {"enabled": settings.subagents_enabled and settings.agent_backend == "deepagents",
            "agents": [{"id": key, "name": item["name"], "description": item["description"]}
                       for key, item in SUBAGENTS.items()]}


@router.get("/threads/{thread_id}/subtasks")
async def list_subtasks(thread_id: str, user: CurrentUser = Depends(get_current_user)):
    thread = await _thread(user.user_id, thread_id)
    rows = await to_thread(subagent_store.list, user.user_id, thread_id, thread["context_version"])
    return {"tasks": [public_task(row) for row in rows]}
