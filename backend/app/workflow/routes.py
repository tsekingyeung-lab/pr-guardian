import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from pydantic import BaseModel

from app.context.workspace import WorkspaceManager
from app.github_client import GitHubFetchError, PRData, fetch_pr_data
from app.observability.models import TraceSpan
from app.observability.rate_limiter import MemoryRateLimiter, RateLimiter
from app.observability.routes import get_trace_store
from app.observability.trace_store import TraceStore
from app.workflow.graph import AgentHandlers, _default_handlers, build_pr_graph
from app.workflow.state import LLMJsonClient, OpenAIJsonClient

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/workflows", tags=["workflows"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


class StartWorkflowRequest(BaseModel):
    pr_url: str


class ResumeWorkflowRequest(BaseModel):
    breakpoint: Literal["select_findings", "approve_patch"]
    selected_finding_ids: list[str] = []
    action: Literal["continue", "abort"] = "continue"
    decision: Literal["approve", "reject", "abort"] | None = None
    feedback: str = ""


def get_workflow_checkpointer(request: Request) -> BaseCheckpointSaver:
    return request.app.state.checkpointer


def get_workflow_llm(request: Request) -> LLMJsonClient:
    client = getattr(request.app.state, "llm_client", None)
    if client is None:
        client = OpenAIJsonClient()
        request.app.state.llm_client = client
    return client


def _get_active_threads(request: Request) -> set[str]:
    active = getattr(request.app.state, "active_threads", None)
    if active is None:
        active = set()
        request.app.state.active_threads = active
    return active


def get_workflow_fetcher() -> Callable[[str], Awaitable[PRData]]:
    return fetch_pr_data


def get_workflow_handlers() -> AgentHandlers | None:
    return None


def get_workspace_manager(request: Request) -> WorkspaceManager:
    wm = getattr(request.app.state, "workspace_manager", None)
    if wm is None:
        wm = WorkspaceManager()
        request.app.state.workspace_manager = wm
    return wm


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        limiter = MemoryRateLimiter()
        request.app.state.rate_limiter = limiter
    return limiter


def _safe_cleanup_workspace(
    workspace_manager: WorkspaceManager | None, thread_id: str
) -> None:
    if workspace_manager is None:
        return
    try:
        workspace_manager.cleanup(thread_id)
    except Exception:
        logger.exception("Failed to clean up workspace for thread %s", thread_id)


async def _safe_mark_trace_failed(
    trace_store: TraceStore | None,
    thread_id: str,
    pr_url: str,
    mode: Literal["live", "replay"],
) -> None:
    if trace_store is None:
        return
    try:
        await trace_store.upsert_trace(thread_id, pr_url, mode, "failed")
    except Exception:
        logger.exception("Failed to mark trace %s as failed", thread_id)


async def acquire_rate_limit_or_raise(
    rate_limiter: RateLimiter, client_ip: str
) -> None:
    """Acquire a rate-limit slot or raise HTTP 503 (backend error) / 429 (limit hit)."""
    try:
        decision = await rate_limiter.acquire_start(client_ip)
    except Exception as exc:
        logger.exception("Rate limiter unavailable for client %s", client_ip)
        raise HTTPException(
            status_code=503,
            detail="Rate limiting service is temporarily unavailable.",
        ) from exc
    if not decision.allowed:
        retry_after = max(1, decision.retry_after_sec)
        detail = (
            "Too many concurrent workflow runs. Please wait for an active run to finish."
            if decision.reason == "max_concurrent_exceeded"
            else "Daily rate limit exceeded. Try the zero-cost Interactive Replay demo instead."
        )
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )


def _format_sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _extract_interrupt(snapshot: Any) -> dict[str, Any] | None:
    for task in getattr(snapshot, "tasks", ()) or ():
        interrupts = getattr(task, "interrupts", ()) or ()
        if interrupts:
            value = interrupts[0].value
            if isinstance(value, dict):
                return value
    return None


def _summarize_node_update(node_name: str, update: Any) -> dict[str, Any]:
    if not isinstance(update, dict):
        return {"node": node_name, "status": "done"}
    status = str(update.get("status", "done"))
    summary: str | None = None
    if node_name == "extract_context":
        ctx = update.get("ast_context")
        if isinstance(ctx, dict):
            if ctx.get("error"):
                summary = f"AST context unavailable: {ctx['error']}"
            else:
                syms = len(ctx.get("modified_symbols", []))
                callers = len(ctx.get("callers", []))
                tests = len(ctx.get("related_tests", []))
                summary = f"Extracted {syms} symbol(s), {callers} caller(s), {tests} test file(s)"
        elif status == "completed_no_findings":
            summary = "No reviewable code changes"
    elif node_name == "triage" and isinstance(update.get("triage"), dict):
        summary = update["triage"].get("summary")
    elif node_name in ("review_correctness", "review_security"):
        count = len(update.get("raw_findings", []))
        summary = f"Found {count} grounded finding(s)"
        status = "reviewed"
    elif node_name == "aggregate_findings":
        count = len(update.get("deduped_findings", []))
        summary = f"{count} deduplicated finding(s)"
    elif node_name == "patcher":
        rev = update.get("patch_revision")
        summary = f"Generated patch revision {rev}" if rev else "Generated patch"
    elif node_name == "sandbox_verify":
        res = update.get("sandbox_result")
        if isinstance(res, dict):
            sb_status = res.get("status", "unknown")
            attempts = res.get("attempts", 0)
            if sb_status == "sandbox_unavailable":
                summary = "Sandbox unavailable — Docker not running"
            else:
                summary = f"Sandbox {sb_status} (attempt {attempts})"
        status = "sandbox_verified"
    payload: dict[str, Any] = {"node": node_name, "status": status}
    if summary:
        payload["summary"] = summary
    return payload


async def _stream_graph_execution(
    graph: Any,
    input_value: Any,
    config: dict[str, Any],
    thread_id: str,
    workspace_manager: WorkspaceManager | None = None,
    trace_store: TraceStore | None = None,
    pr_url: str = "",
    mode: Literal["live", "replay"] = "live",
) -> AsyncIterator[str]:
    async for chunk in graph.astream(input_value, config=config, stream_mode="updates"):
        if not isinstance(chunk, dict):
            continue
        for node_name, update in chunk.items():
            if node_name == "__interrupt__":
                continue
            yield _format_sse("node", _summarize_node_update(node_name, update))
            if isinstance(update, dict):
                raw_spans = update.get("trace_spans")
                if isinstance(raw_spans, list):
                    for raw_span in raw_spans:
                        try:
                            span = TraceSpan.model_validate(raw_span)
                        except Exception:
                            logger.exception("Invalid trace span emitted by %s", node_name)
                            continue
                        if trace_store is not None:
                            try:
                                await trace_store.add_span(span)
                            except Exception:
                                logger.exception(
                                    "Failed to persist trace span %s for thread %s",
                                    span.span_id,
                                    thread_id,
                                )
                        yield _format_sse("trace_span", span.model_dump())

    snapshot = await graph.aget_state(config)
    values = dict(snapshot.values) if snapshot.values else {}
    effective_pr_url = pr_url or str(values.get("pr_url", ""))
    pending = _extract_interrupt(snapshot)
    if pending is not None:
        if trace_store is not None:
            try:
                await trace_store.upsert_trace(
                    thread_id,
                    effective_pr_url,
                    mode,
                    str(values.get("status", "interrupted")),
                )
            except Exception:
                logger.exception("Failed to update trace status for thread %s", thread_id)
        yield _format_sse(
            "interrupt",
            {
                "thread_id": thread_id,
                "breakpoint": pending.get("breakpoint"),
                "payload": pending,
            },
        )
    else:
        _safe_cleanup_workspace(workspace_manager, thread_id)
        final_status = str(values.get("status", "completed"))
        if trace_store is not None:
            try:
                await trace_store.upsert_trace(
                    thread_id, effective_pr_url, mode, final_status
                )
            except Exception:
                logger.exception("Failed to finalize trace for thread %s", thread_id)
        yield _format_sse(
            "complete",
            {
                "thread_id": thread_id,
                "status": final_status,
                "state": values,
            },
        )


@router.post("/start")
async def start_workflow(
    req: StartWorkflowRequest,
    request: Request,
    checkpointer: BaseCheckpointSaver = Depends(get_workflow_checkpointer),
    llm: LLMJsonClient = Depends(get_workflow_llm),
    fetcher: Callable[[str], Awaitable[PRData]] = Depends(get_workflow_fetcher),
    handlers: AgentHandlers | None = Depends(get_workflow_handlers),
    workspace_manager: WorkspaceManager = Depends(get_workspace_manager),
    trace_store: TraceStore = Depends(get_trace_store),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
) -> StreamingResponse:
    client_ip = request.client.host if request.client else "unknown"
    await acquire_rate_limit_or_raise(rate_limiter, client_ip)

    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    async def event_generator() -> AsyncIterator[str]:
        try:
            yield _format_sse("thread", {"thread_id": thread_id})
            yield _format_sse("status", {"message": "Fetching PR metadata and diff..."})
            pr = await fetcher(req.pr_url)
            await trace_store.upsert_trace(thread_id, req.pr_url, "live", "started")
            yield _format_sse(
                "status",
                {
                    "message": f"Starting workflow for {pr.owner}/{pr.repo}#{pr.number}: {pr.title}",
                    "truncated": pr.truncated,
                },
            )
            effective_handlers = (
                handlers
                if handlers is not None
                else _default_handlers(workspace_manager=workspace_manager)
            )
            graph = build_pr_graph(llm, checkpointer, handlers=effective_handlers)
            initial_state = {
                "thread_id": thread_id,
                "pr_url": req.pr_url,
                "pr_data": pr.model_dump(),
                "raw_findings": [],
                "trace_spans": [],
                "patch_revision": 0,
                "sandbox_retries": 0,
                "mode": "live",
                "replay_case_id": None,
                "status": "started",
            }
            async for frame in _stream_graph_execution(
                graph,
                initial_state,
                config,
                thread_id,
                workspace_manager=workspace_manager,
                trace_store=trace_store,
                pr_url=req.pr_url,
                mode="live",
            ):
                yield frame
        except (ValueError, GitHubFetchError) as exc:
            _safe_cleanup_workspace(workspace_manager, thread_id)
            await _safe_mark_trace_failed(trace_store, thread_id, req.pr_url, "live")
            yield _format_sse("error", {"message": str(exc)})
        except Exception:
            _safe_cleanup_workspace(workspace_manager, thread_id)
            await _safe_mark_trace_failed(trace_store, thread_id, req.pr_url, "live")
            logger.exception("Workflow %s failed", thread_id)
            yield _format_sse("error", {"message": "Workflow failed due to an internal error."})
        finally:
            try:
                await rate_limiter.release_concurrent(client_ip)
            except Exception:
                logger.exception("Failed to release rate limit slot for %s", client_ip)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.get("/{thread_id}")
async def get_workflow_state(
    thread_id: str,
    checkpointer: BaseCheckpointSaver = Depends(get_workflow_checkpointer),
    llm: LLMJsonClient = Depends(get_workflow_llm),
    handlers: AgentHandlers | None = Depends(get_workflow_handlers),
) -> dict[str, Any]:
    config = {"configurable": {"thread_id": thread_id}}
    graph = build_pr_graph(llm, checkpointer, handlers=handlers)
    snapshot = await graph.aget_state(config)
    if not snapshot.values:
        raise HTTPException(status_code=404, detail="Workflow thread not found")
    values = dict(snapshot.values)
    pending = _extract_interrupt(snapshot)
    return {
        "thread_id": thread_id,
        "status": values.get("status", "unknown"),
        "next_nodes": list(snapshot.next),
        "interrupt": pending,
        "state": values,
    }


@router.post("/{thread_id}/resume")
async def resume_workflow(
    thread_id: str,
    req: ResumeWorkflowRequest,
    request: Request,
    checkpointer: BaseCheckpointSaver = Depends(get_workflow_checkpointer),
    llm: LLMJsonClient = Depends(get_workflow_llm),
    handlers: AgentHandlers | None = Depends(get_workflow_handlers),
    workspace_manager: WorkspaceManager = Depends(get_workspace_manager),
    trace_store: TraceStore = Depends(get_trace_store),
) -> StreamingResponse:
    active_threads = _get_active_threads(request)
    if thread_id in active_threads:
        raise HTTPException(
            status_code=409,
            detail="Workflow thread is already resuming",
        )

    config = {"configurable": {"thread_id": thread_id}}
    effective_handlers = (
        handlers
        if handlers is not None
        else _default_handlers(workspace_manager=workspace_manager)
    )
    graph = build_pr_graph(llm, checkpointer, handlers=effective_handlers)
    snapshot = await graph.aget_state(config)
    if not snapshot.values:
        raise HTTPException(status_code=404, detail="Workflow thread not found")

    if snapshot.values.get("mode") == "replay":
        raise HTTPException(
            status_code=409,
            detail="Cannot resume a replay workflow via the live workflow endpoint",
        )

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

    pr_url = str(snapshot.values.get("pr_url", ""))
    active_threads.add(thread_id)

    async def event_generator() -> AsyncIterator[str]:
        try:
            async for frame in _stream_graph_execution(
                graph,
                Command(resume=resume_payload),
                config,
                thread_id,
                workspace_manager=workspace_manager,
                trace_store=trace_store,
                pr_url=pr_url,
                mode="live",
            ):
                yield frame
        except (ValueError, GitHubFetchError) as exc:
            await _safe_mark_trace_failed(trace_store, thread_id, pr_url, "live")
            yield _format_sse("error", {"message": str(exc)})
        except Exception:
            await _safe_mark_trace_failed(trace_store, thread_id, pr_url, "live")
            logger.exception("Resume failed for workflow %s", thread_id)
            yield _format_sse("error", {"message": "Resume failed due to an internal error."})
        finally:
            active_threads.discard(thread_id)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
