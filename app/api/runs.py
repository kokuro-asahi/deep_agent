from asyncio import to_thread
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.auth import get_current_user, require_own_user
from app.business_store import business_store
from app.observability import current_request_id
from app.schemas import CurrentUser, RunAccepted, RunCreateRequest, RunRequest, RunResponse
from app.services import RunService
from app.background_runs import background_runs, subscribe_run
from app.run_events import run_event_store
from app.models import request_model_spec
from app.credential_redaction import model_credentials

router = APIRouter(prefix="/v1", tags=["runs"])


class BrowserTiming(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_name: Literal["browser.first_text_rendered", "browser.terminal_received"]
    duration_ms: int = Field(strict=True, ge=0, le=2_147_483_647)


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
    service = RunService()
    if request.stream:
        await service.validate_thread_exists(request)
        accepted = await background_runs.submit(service, request)
        if response is not None:
            response.status_code = 202
            response.headers["Cache-Control"] = "no-store"
        return RunAccepted(**accepted)
    return await service.run_json(request)


async def owned_run(user_id, run_id, *, replay=None):
    row = await to_thread(run_event_store.get_run, user_id, run_id)
    if row is None:
        raise HTTPException(404, detail="任务不存在")
    if "/v1/artifacts/sandbox/" in (row.get("message") or ""):
        row["message"], replacements = await to_thread(run_event_store.repair_delivery, row, replay is not None)
        if replay is not None and replacements:
            replay.update(deltas=replacements, message=row["message"])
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


@router.post("/runs/{run_id}/timing", status_code=204)
async def report_browser_timing(run_id: str, body: BrowserTiming, user: CurrentUser = Depends(get_current_user)):
    await owned_run(user.user_id, run_id)
    await to_thread(business_store.record_browser_timing, current_request_id(), run_id, user.user_id,
                    body.event_name, body.duration_ms)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, after: int = Query(0, ge=0, le=9223372036854775807),
                     last_event_id: str | None = Header(None),
                     user: CurrentUser = Depends(get_current_user)):
    return await event_response(user.user_id, run_id, after, last_event_id)


async def event_response(user_id: str, run_id: str, after: int, last_event_id: str | None):
    replay = {}
    await owned_run(user_id, run_id, replay=replay)
    if last_event_id is not None:
        try:
            after = max(after, int(last_event_id))
        except ValueError:
            raise HTTPException(422, detail="Last-Event-ID 必须为非负整数")
        if not 0 <= int(last_event_id) <= 9223372036854775807:
            raise HTTPException(422, detail="Last-Event-ID 必须为非负整数")
    events = subscribe_run(user_id, run_id, after, replay=replay)
    return StreamingResponse(events, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
