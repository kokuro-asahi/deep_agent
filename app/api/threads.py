from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from starlette.concurrency import run_in_threadpool

from app.auth import get_admin_user, get_current_user, require_own_user
from app.business_store import business_store
from app.config import get_settings
from app.errors import raise_thread_not_found
from app.sandbox.workspace import list_workspace_files, preview_workspace_file, workspace_file_content

from app.schemas import (
    CurrentUser,
    ThreadMessagesResponse,
    UserListResponse,
    UserThreadsResponse,
)
from app.services import RunService
from app.memory_summaries import list_memory_summaries
from app.thread_deletion import delete_thread

router = APIRouter(prefix="/v1/threads", tags=["threads"])


@router.get("/users", response_model=UserListResponse)
async def users(limit: int = Query(default=100, ge=1, le=500), user: CurrentUser = Depends(get_admin_user)):
    return await RunService().users(limit)


@router.get("/mine", response_model=UserThreadsResponse)
async def my_threads(
    limit: int = Query(default=100, ge=1, le=500),
    user: CurrentUser = Depends(get_current_user),
):
    return await RunService().threads(user.user_id, limit)


@router.get("/by-user/{user_id}", response_model=UserThreadsResponse)
async def user_threads(
    user_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    user: CurrentUser = Depends(get_current_user),
):
    return await RunService().threads(require_own_user(user, user_id), limit)


@router.get("/{thread_id}/messages", response_model=ThreadMessagesResponse)
async def messages(
    thread_id: str,
    user_id: str | None = Query(default=None, min_length=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
):
    return await RunService().messages(require_own_user(user, user_id), thread_id, page, page_size)


@router.delete("/{thread_id}", status_code=204, responses={
    404: {"description": "会话不存在或不属于当前用户"},
    409: {"description": "会话或后台子任务仍在执行"},
})
async def remove_thread(thread_id: str, user_id: str | None = Query(default=None, min_length=1),
                        user: CurrentUser = Depends(get_current_user)):
    await delete_thread(require_own_user(user, user_id), thread_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/{thread_id}/files")
def workspace_files(
    thread_id: str,
    path: str = Query(default="/workspace", min_length=1, max_length=1024),
    cursor: str = Query(default="", max_length=2048),
    user: CurrentUser = Depends(get_current_user),
):
    if not business_store.get_thread(user.user_id, thread_id):
        raise_thread_not_found()
    return list_workspace_files(get_settings(), user.user_id, thread_id, path, cursor)


@router.get("/{thread_id}/summaries")
async def memory_summaries(
    thread_id: str,
    response: Response,
    context_version: int | None = Query(default=None, ge=1),
    cursor: UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    return await run_in_threadpool(
        list_memory_summaries, user.user_id, thread_id,
        context_version=context_version, cursor=str(cursor) if cursor else None, limit=limit,
    )


@router.get('/{thread_id}/files/preview')
def file_preview(thread_id: str, response: Response, path: str = Query(min_length=1, max_length=1024),
                 user: CurrentUser = Depends(get_current_user)):
    if not business_store.get_thread(user.user_id, thread_id):
        raise_thread_not_found()
    response.headers['Cache-Control'] = 'private, no-store'
    return preview_workspace_file(get_settings(), user.user_id, thread_id, path)


@router.get('/{thread_id}/files/content')
def file_content(thread_id: str, path: str = Query(min_length=1, max_length=1024), download: bool = False,
                 user: CurrentUser = Depends(get_current_user)):
    if not business_store.get_thread(user.user_id, thread_id):
        raise_thread_not_found()
    return workspace_file_content(get_settings(), user.user_id, thread_id, path, download=download)
