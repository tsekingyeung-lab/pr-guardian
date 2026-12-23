import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from pydantic import BaseModel

from app.observability.routes import get_trace_store
from app.observability.trace_store import TraceStore
from app.replay.engine import (
    build_replay_handlers,
    get_replay_case,
    get_replay_span_meta,
    list_replay_cases,
)
from app.workflow.graph import build_pr_graph
from app.workflow.routes import (
    ResumeWorkflowRequest,
    _SSE_HEADERS,
    _extract_interrupt,
    _format_sse,
    _get_active_threads,
    _safe_mark_trace_failed,
    _stream_graph_execution,
    get_workflow_checkpointer,
    get_workflow_llm,
)
from app.workflow.state import LLMJsonClient

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/replay", tags=["replay"])


class StartReplayRequest(BaseModel):
    case_id: str


@router.get("/cases")
async def get_replay_cases() -> dict[str, Any]:
    return {"cases": [c.model_dump() for c in list_replay_cases()]}


@router.post("/start")
async def start_replay(
    req: StartReplayRequest,
    request: Request,
    checkpointer: BaseCheckpointSaver = Depends(get_workflow_checkpointer),
    llm: LLMJsonClient = Depends(get_workflow_llm),
    trace_store: TraceStore = Depends(get_trace_store),
) -> StreamingResponse:
    try:
        meta = get_replay_case(req.case_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=404, detail=f"Replay case not found: {req.case_id}"
        ) from exc

    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator() -> AsyncIterator[str]:
        try:
            yield _format_sse("thread", {"thread_id": thread_id})
            yield _format_sse(
                "status",
                {
                    "message": f"Starting replay demo: {meta.title}",
                    "mode": "replay",
                    "case_id": meta.id,
                },
            )
            await trace_store.upsert_trace(thread_id, meta.pr_url, "replay", "started")
            _meta, pr, handlers, _span_map = build_replay_handlers(meta.id)
            graph = build_pr_graph(
                llm,
                checkpointer,
                handlers=handlers,
                span_meta_provider=lambda node, attempt=1: get_replay_span_meta(
                    meta.id, node, attempt
                ),
            )
            initial_state = {
                "thread_id": thread_id,
                "pr_url": meta.pr_url,
                "pr_data": pr.model_dump(),
                "raw_findings": [],
                "trace_spans": [],
                "patch_revision": 0,
                "sandbox_retries": 0,
                "mode": "replay",
                "replay_case_id": meta.id,
                "status": "started",
            }
            async for frame in _stream_graph_execution(
                graph,
                initial_state,
                config,
                thread_id,
                trace_store=trace_store,
                pr_url=meta.pr_url,
                mode="replay",
            ):
                yield frame
        except Exception:
            await _safe_mark_trace_failed(trace_store, thread_id, meta.pr_url, "replay")
            logger.exception("Replay %s (case %s) failed", thread_id, meta.id)
            yield _format_sse(
                "error", {"message": "Replay failed due to an internal error."}
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/{thread_id}/resume")
async def resume_replay(
    thread_id: str,
    req: ResumeWorkflowRequest,
    request: Request,
    checkpointer: BaseCheckpointSaver = Depends(get_workflow_checkpointer),
    llm: LLMJsonClient = Depends(get_workflow_llm),
    trace_store: TraceStore = Depends(get_trace_store),
) -> StreamingResponse:
    active_threads = _get_active_threads(request)
    if thread_id in active_threads:
        raise HTTPException(
            status_code=409,
            detail="Workflow thread is already resuming",
        )

    config = {"configurable": {"thread_id": thread_id}}
    probe_graph = build_pr_graph(llm, checkpointer)
    snapshot = await probe_graph.aget_state(config)
    if not snapshot.values:
        raise HTTPException(status_code=404, detail="Replay thread not found")

    if snapshot.values.get("mode") != "replay":
        raise HTTPException(
            status_code=409,
            detail="Cannot resume a non-replay workflow via the replay endpoint",
        )

    case_id = snapshot.values.get("replay_case_id")
    if not isinstance(case_id, str) or not case_id:
        raise HTTPException(
            status_code=409,
            detail="Replay checkpoint is missing replay_case_id",
        )

    pr_url = str(snapshot.values.get("pr_url", ""))

    pending = _extract_interrupt(snapshot)
    if pending is None:
        raise HTTPException(
            status_code=409,
            detail="Workflow thread is not currently paused at a checkpoint",
        )
    active_bp = pending.get("breakpoint")
    if active_bp != req.breakpoint:
        raise HTTPException(
            status_code=409,
            detail=f"Expected breakpoint '{active_bp}', got '{req.breakpoint}'",
        )

    if req.breakpoint == "select_findings":
        resume_payload: dict[str, Any] = {
            "selected_finding_ids": req.selected_finding_ids,
            "action": req.action,
        }
    else:
        if req.decision is None:
            raise HTTPException(
                status_code=422,
                detail="Field 'decision' is required when resuming 'approve_patch'",
            )
        resume_payload = {
            "decision": req.decision,
            "feedback": req.feedback,
        }

    _meta, _pr, handlers, _span_map = build_replay_handlers(case_id)
    graph = build_pr_graph(
        llm,
        checkpointer,
        handlers=handlers,
        span_meta_provider=lambda node, attempt=1: get_replay_span_meta(
            case_id, node, attempt
        ),
    )

    active_threads.add(thread_id)

    async def event_generator() -> AsyncIterator[str]:
        try:
            async for frame in _stream_graph_execution(
                graph,
                Command(resume=resume_payload),
                config,
                thread_id,
                trace_store=trace_store,
                pr_url=pr_url,
                mode="replay",
            ):
                yield frame
        except Exception:
            await _safe_mark_trace_failed(trace_store, thread_id, pr_url, "replay")
            logger.exception("Replay resume failed for %s", thread_id)
            yield _format_sse(
                "error", {"message": "Replay resume failed due to an internal error."}
            )
        finally:
            active_threads.discard(thread_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
