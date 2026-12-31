from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
from asyncio import to_thread

from app.api.auth import router as auth_router
from app.api.admin import router as admin_router
from app.config import get_settings
from app.api.runs import router as runs_router
from app.api.models import router as models_router
from app.api.artifacts import router as artifacts_router
from app.api.skills import router as skills_router
from app.api.threads import router as threads_router
from app.api.subagents import router as subagents_router
from app.api.uploads import router as uploads_router
from app.api.public import router as public_router
from app.subagents import subagent_worker
from app.background_runs import background_runs
from app.run_events import run_event_store
from app.business_store import business_store
from app.errors import http_exception_handler, unhandled_exception_handler, validation_exception_handler
from app.request_logging import request_log_middleware
from app.runtime import runtime


def create_app() -> FastAPI:
    app = FastAPI(title="Deep Agents Interface Backend", version="0.1.0")
    static_dir = Path(__file__).resolve().parent / "static"
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(get_settings().cors_allowed_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.middleware("http")(request_log_middleware)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    app.include_router(public_router)
    # Only the bundled workspace uses login and account management. Its routes
    # are separate from the public integration contract and OpenAPI schema.
    for router in (auth_router, admin_router, runs_router, artifacts_router,
                   skills_router, threads_router, subagents_router, uploads_router, models_router):
        app.include_router(router, prefix="/_ui", include_in_schema=False)

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.on_event("startup")
    async def startup() -> None:
        await to_thread(business_store.start)
        await to_thread(run_event_store.recover_interrupted)
        await to_thread(runtime.start)
        subagent_worker.start()

    @app.on_event("shutdown")
    async def shutdown() -> None:
        await background_runs.stop()
        await subagent_worker.stop()
        await runtime.close_model_clients()
        await to_thread(runtime.stop)
        await to_thread(business_store.stop)

    return app


app = create_app()
