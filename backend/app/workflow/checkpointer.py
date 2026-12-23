from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool


def create_memory_checkpointer() -> MemorySaver:
    """Create an in-memory LangGraph checkpointer for tests and local runs."""
    return MemorySaver()


@asynccontextmanager
async def create_postgres_checkpointer(
    database_url: str,
) -> AsyncIterator[AsyncPostgresSaver]:
    """Open a pooled AsyncPostgresSaver, ensure checkpoint tables exist, and yield it.

    Note: On Windows, use ``python run_server.py`` so ``WindowsSelectorEventLoopPolicy``
    is configured before uvicorn creates the event loop.
    """
    pool = AsyncConnectionPool(
        conninfo=database_url,
        open=False,
        max_size=10,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    await pool.open()
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()
