import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.context.workspace import WorkspaceManager
from app.github_client import GitHubFetchError, PRData, fetch_pr_data
from app.observability.rate_limiter import (
    MemoryRateLimiter,
    RateLimiter,
    create_redis_rate_limiter,
)
from app.observability.routes import router as observability_router
from app.observability.trace_store import MemoryTraceStore, create_postgres_trace_store
from app.replay.routes import router as replay_router
from app.reviewer import LLMStreamClient, OpenAIStreamClient, stream_pr_review
from app.workflow.checkpointer import (
    create_memory_checkpointer,
    create_postgres_checkpointer,
)
from app.workflow.routes import (
    acquire_rate_limit_or_raise,
    get_rate_limiter,
    router as workflow_router,
)
from app.workflow.state import OpenAIJsonClient

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    llm_client = OpenAIJsonClient()
    app.state.llm_client = llm_client
    app.state.active_threads = set()
    workspace_manager = WorkspaceManager()
    try:
        workspace_manager.cleanup_stale()
    except Exception:
        logger.exception("Failed to clean up stale workspaces on startup")
    app.state.workspace_manager = workspace_manager

    database_url = os.getenv("DATABASE_URL")
    redis_url = os.getenv("REDIS_URL")
    redis_client = None

    async with AsyncExitStack() as stack:
        if redis_url:
            limiter = create_redis_rate_limiter(redis_url)
            redis_client = limiter._redis
            app.state.rate_limiter = limiter
        else:
            app.state.rate_limiter = MemoryRateLimiter()

        try:
            if database_url:
                app.state.checkpointer = await stack.enter_async_context(
                    create_postgres_checkpointer(database_url)
                )
                app.state.trace_store = await stack.enter_async_context(
                    create_postgres_trace_store(database_url)
                )
            else:
                app.state.checkpointer = create_memory_checkpointer()
                app.state.trace_store = MemoryTraceStore()
            yield
        finally:
            if redis_client is not None:
                try:
                    await redis_client.aclose()
                except Exception:
                    logger.exception("Failed to close Redis client")
            await llm_client.aclose()


app = FastAPI(title="PR Guardian API", version="0.4.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Retry-After"],
)

app.include_router(workflow_router)
app.include_router(observability_router)
app.include_router(replay_router)


class ReviewRequest(BaseModel):
    pr_url: str


def get_pr_fetcher() -> Callable[[str], Awaitable[PRData]]:
    return fetch_pr_data


def get_llm_client() -> LLMStreamClient:
    return OpenAIStreamClient()


def _format_sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/reviews/stream")
async def stream_review_endpoint(
    req: ReviewRequest,
    request: Request,
    fetcher: Callable[[str], Awaitable[PRData]] = Depends(get_pr_fetcher),
    llm: LLMStreamClient = Depends(get_llm_client),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> StreamingResponse:
    client_ip = request.client.host if request.client else "unknown"
    await acquire_rate_limit_or_raise(rate_limiter, client_ip)

    async def event_generator() -> AsyncIterator[str]:
        try:
            yield _format_sse("status", {"message": "Fetching PR metadata and diff..."})
            pr = await fetcher(req.pr_url)
            yield _format_sse(
                "status",
                {
                    "message": f"Reviewing {pr.owner}/{pr.repo}#{pr.number}: {pr.title}",
                    "truncated": pr.truncated,
                },
            )
            async for item in stream_pr_review(pr, llm):
                if item["event"] == "token":
                    yield _format_sse("token", {"text": item["data"]})
                elif item["event"] == "result":
                    yield _format_sse("result", item["data"].model_dump())
        except (ValueError, GitHubFetchError) as exc:
            yield _format_sse("error", {"message": str(exc)})
        except Exception as exc:
            yield _format_sse("error", {"message": f"Review failed: {exc}"})
        finally:
            try:
                await rate_limiter.release_concurrent(client_ip)
            except Exception:
                logger.exception("Failed to release rate limit slot for %s", client_ip)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
