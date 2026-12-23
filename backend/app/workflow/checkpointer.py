from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver


def create_memory_checkpointer() -> MemorySaver:
    """Create an in-memory LangGraph checkpointer for tests and local runs."""
    return MemorySaver()


@asynccontextmanager
async def create_postgres_checkpointer(
    database_url: str,
) -> AsyncIterator[AsyncPostgresSaver]:
    """Open an AsyncPostgresSaver, ensure checkpoint tables exist, and yield it.

    Note: On Windows, callers using psycopg async should configure
    ``asyncio.WindowsSelectorEventLoopPolicy`` before running the event loop.
    """
    async with AsyncPostgresSaver.from_conn_string(database_url) as saver:
        await saver.setup()
        yield saver
