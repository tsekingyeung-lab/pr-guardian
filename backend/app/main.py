import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.context.workspace import WorkspaceManager
from app.github_client import GitHubFetchError, PRData, fetch_pr_data
from app.reviewer import LLMStreamClient, OpenAIStreamClient, stream_pr_review
from app.workflow.checkpointer import (
    create_memory_checkpointer,
    create_postgres_checkpointer,
)
from app.workflow.routes import router as workflow_router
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
    try:
        if database_url:
            async with create_postgres_checkpointer(database_url) as saver:
                app.state.checkpointer = saver
                yield
        else:
            app.state.checkpointer = create_memory_checkpointer()
            yield
    finally:
        await llm_client.aclose()


app = FastAPI(title="PR Guardian API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(workflow_router)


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
    fetcher: Callable[[str], Awaitable[PRData]] = Depends(get_pr_fetcher),
    llm: LLMStreamClient = Depends(get_llm_client),
) -> StreamingResponse:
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

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
