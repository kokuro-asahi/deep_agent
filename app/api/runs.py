from asyncio import to_thread

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse

from app.auth import get_current_user, require_own_user
from app.schemas import CurrentUser, RunAccepted, RunCreateRequest, RunRequest, RunResponse
from app.services import RunService
from app.skills import skill_registry
from app.background_runs import background_runs, subscribe_run
from app.run_events import run_event_store
from app.models import request_model_spec
from app.credential_redaction import model_credentials

router = APIRouter(prefix="/v1", tags=["runs"])


@router.post("/runs", response_model=RunAccepted | RunResponse,
             responses={202: {"model": RunAccepted}})
async def create_run(body: RunCreateRequest, user: CurrentUser = Depends(get_current_user), response: Response = None):
    user_id = require_own_user(user, body.user_id)
    request = RunRequest.model_validate({**body.model_dump(), "user_id": user_id})
    return await submit_run(request, response)


async def submit_run(request: RunRequest, response: Response):
    # Background tasks inherit this context; resetting it does not affect them.
    with model_credentials(request.api_key):
        return await _submit_run(request, response)


async def _submit_run(request: RunRequest, response: Response):
    request_model_spec(request)
    if not request.thread_id:
        try:
            skill_registry.paths_for(request.active_skill_ids)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    service = RunService()
    if request.stream:
        await service.validate_thread_exists(request)
        accepted = await background_runs.submit(service, request)
        if response is not None:
            response.status_code = 202
            response.headers["Cache-Control"] = "no-store"
        return RunAccepted(**accepted)
    return await service.run_json(request)


async def owned_run(user_id, run_id):
    row = await to_thread(run_event_store.get_run, user_id, run_id)
    if row is None:
        raise HTTPException(404, detail="任务不存在")
    return row


async def cancel_owned_run(user_id, run_id):
    row = await to_thread(run_event_store.request_cancel, user_id, run_id)
    if row is None:
        raise HTTPException(404, detail="任务不存在")
    return row


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, response: Response, user: CurrentUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return await cancel_owned_run(user.user_id, run_id)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, response: Response, user: CurrentUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return await owned_run(user.user_id, run_id)


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, after: int = Query(0, ge=0, le=9223372036854775807),
                     last_event_id: str | None = Header(None),
                     user: CurrentUser = Depends(get_current_user)):
    return await event_response(user.user_id, run_id, after, last_event_id)


async def event_response(user_id: str, run_id: str, after: int, last_event_id: str | None, *, transform=None):
    await owned_run(user_id, run_id)
    if last_event_id is not None:
        try:
            after = max(after, int(last_event_id))
        except ValueError:
            raise HTTPException(422, detail="Last-Event-ID 必须为非负整数")
        if not 0 <= int(last_event_id) <= 9223372036854775807:
            raise HTTPException(422, detail="Last-Event-ID 必须为非负整数")
    events = subscribe_run(user_id, run_id, after, transform=transform) if transform else subscribe_run(user_id, run_id, after)
    return StreamingResponse(events, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
