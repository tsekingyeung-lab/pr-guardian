import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.github_client import GitHubFetchError, PRData, fetch_pr_data
from app.reviewer import LLMStreamClient, OpenAIStreamClient, stream_pr_review

app = FastAPI(title="PR Guardian API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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
