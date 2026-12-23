import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.observability.trace_store import MemoryTraceStore, TraceStore

router = APIRouter(prefix="/api", tags=["observability"])

_EVAL_REPORT_PATH = Path(__file__).resolve().parents[2] / "evals" / "latest_report.json"


def get_trace_store(request: Request) -> TraceStore:
    store = getattr(request.app.state, "trace_store", None)
    if store is None:
        store = MemoryTraceStore()
        request.app.state.trace_store = store
    return store


@router.get("/traces")
async def list_traces(
    limit: int = 50,
    trace_store: TraceStore = Depends(get_trace_store),
) -> dict[str, Any]:
    summaries = await trace_store.list_traces(limit=limit)
    return {"traces": [s.model_dump() for s in summaries]}


@router.get("/traces/{thread_id}")
async def get_trace_detail(
    thread_id: str,
    trace_store: TraceStore = Depends(get_trace_store),
) -> dict[str, Any]:
    summary = await trace_store.get_trace(thread_id)
    if summary is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    return summary.model_dump()


@router.get("/evals/latest")
async def get_latest_eval_report() -> dict[str, Any]:
    if not _EVAL_REPORT_PATH.is_file():
        raise HTTPException(status_code=404, detail="No eval report found")
    try:
        return json.loads(_EVAL_REPORT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load eval report: {exc}") from exc
