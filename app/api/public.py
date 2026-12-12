"""Frontend integration API: user_id selects business data, with no login dependency."""

from asyncio import to_thread
from functools import partial
from uuid import UUID

from fastapi import APIRouter, File, Header, Query, Response, UploadFile

from app.api.artifacts import artifact_response
from app.api.runs import cancel_owned_run, event_response, owned_run, submit_run
from app.api.uploads import store_attachment
from app.artifact_links import public_artifact_links
from app.business_store import business_store
from app.config import get_settings
from app.errors import raise_thread_not_found
from app.memory_summaries import list_memory_summaries
from app.models import model_catalog
from app.sandbox.workspace import list_workspace_files, preview_workspace_file, workspace_file_content
from app.schemas import RunAccepted, RunRequest, RunResponse, ThreadMessagesResponse, UserListResponse, UserThreadsResponse
from app.services import RunService
from app.skills import skill_registry
from app.subagent_store import public_task, subagent_store
from app.subagents import SUBAGENTS
from app.thread_deletion import delete_thread


router = APIRouter(prefix="/v1", tags=["frontend-integration"])


@router.get("/models")
async def models(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return model_catalog()


@router.post("/runs", response_model=RunAccepted | RunResponse, responses={202: {"model": RunAccepted}})
async def create_run(body: RunRequest, response: Response):
    result = await submit_run(body, response)
    response.headers["Cache-Control"] = "no-store"
    return await to_thread(public_artifact_links, result, user_id=body.user_id)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, response: Response, user_id: str = Query(min_length=1)):
    response.headers["Cache-Control"] = "no-store"
    return await owned_run(user_id, run_id)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, response: Response, user_id: str = Query(min_length=1)):
    response.headers["Cache-Control"] = "no-store"
    return await cancel_owned_run(user_id, run_id)


@router.get("/runs/{run_id}/events")
async def events(run_id: str, user_id: str = Query(min_length=1),
                 after: int = Query(0, ge=0, le=9223372036854775807),
                 last_event_id: str | None = Header(None)):
    return await event_response(user_id, run_id, after, last_event_id,
                                transform=partial(public_artifact_links, user_id=user_id))


@router.get("/skills")
async def skills():
    return {"skills": [skill.public_dict() for skill in skill_registry.list()]}


@router.get("/subagents")
async def subagents():
    settings = get_settings()
    return {"enabled": settings.subagents_enabled and settings.agent_backend == "deepagents",
            "agents": [{"id": key, "name": item["name"], "description": item["description"]}
                       for key, item in SUBAGENTS.items()]}


@router.get("/threads/users", response_model=UserListResponse)
async def users(limit: int = Query(100, ge=1, le=500)):
    return await RunService().users(limit)


@router.get("/threads/mine", response_model=UserThreadsResponse)
async def threads_for_user(user_id: str = Query(min_length=1), limit: int = Query(100, ge=1, le=500)):
    return await RunService().threads(user_id, limit)


@router.get("/threads/by-user/{user_id}", response_model=UserThreadsResponse)
async def threads_by_user(user_id: str, limit: int = Query(100, ge=1, le=500)):
    return await RunService().threads(user_id, limit)


@router.get("/threads/{thread_id}/messages", response_model=ThreadMessagesResponse)
async def messages(thread_id: str, response: Response, user_id: str = Query(min_length=1),
                   page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100)):
    response.headers["Cache-Control"] = "no-store"
    result = await RunService().messages(user_id, thread_id, page, page_size)
    return await to_thread(public_artifact_links, result, user_id=user_id)


@router.delete("/threads/{thread_id}", status_code=204, responses={
    404: {"description": "该业务 user_id 下不存在此会话"},
    409: {"description": "会话或后台子任务仍在执行"},
})
async def remove_thread(thread_id: str, user_id: str = Query(min_length=1)):
    await delete_thread(user_id, thread_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


def thread_for(user_id: str, thread_id: str):
    thread = business_store.get_thread(user_id, thread_id)
    if not thread:
        raise_thread_not_found()
    return thread


@router.get("/threads/{thread_id}/files")
def files(thread_id: str, user_id: str = Query(min_length=1),
          path: str = Query("/workspace", min_length=1, max_length=1024),
          cursor: str = Query("", max_length=2048)):
    thread_for(user_id, thread_id)
    return list_workspace_files(get_settings(), user_id, thread_id, path, cursor)


@router.get("/threads/{thread_id}/files/preview")
def preview(thread_id: str, response: Response, user_id: str = Query(min_length=1),
            path: str = Query(min_length=1, max_length=1024)):
    thread_for(user_id, thread_id)
    response.headers["Cache-Control"] = "private, no-store"
    return preview_workspace_file(get_settings(), user_id, thread_id, path)


@router.get("/threads/{thread_id}/files/content")
def content(thread_id: str, user_id: str = Query(min_length=1),
            path: str = Query(min_length=1, max_length=1024), download: bool = False):
    thread_for(user_id, thread_id)
    return workspace_file_content(get_settings(), user_id, thread_id, path, download=download)


@router.get("/threads/{thread_id}/summaries")
async def summaries(thread_id: str, response: Response, user_id: str = Query(min_length=1),
                    context_version: int | None = Query(None, ge=1), cursor: UUID | None = None,
                    limit: int = Query(20, ge=1, le=100)):
    response.headers["Cache-Control"] = "no-store"
    return await to_thread(list_memory_summaries, user_id, thread_id,
                           context_version=context_version, cursor=str(cursor) if cursor else None, limit=limit)


@router.get("/threads/{thread_id}/subtasks")
async def subtasks(thread_id: str, response: Response, user_id: str = Query(min_length=1)):
    response.headers["Cache-Control"] = "no-store"
    thread = await to_thread(thread_for, user_id, thread_id)
    rows = await to_thread(subagent_store.list, user_id, thread_id, thread["context_version"])
    return await to_thread(public_artifact_links, {"tasks": [public_task(row) for row in rows]}, user_id=user_id)


@router.post("/attachments", status_code=201)
def upload(response: Response, user_id: str = Query(min_length=1), file: UploadFile = File(...)):
    return store_attachment(response, file, user_id)


@router.get("/artifacts/sandbox/{token}/{file_name}")
def artifact(token: str, file_name: str, preview: bool = False):
    # The server-issued descriptor locates and verifies the delivered object.
    return artifact_response(token, file_name, preview=preview)
