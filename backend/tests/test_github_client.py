import httpx
import pytest
from app.github_client import GitHubFetchError, fetch_pr_data, parse_pr_url


def test_parse_pr_url_valid():
    assert parse_pr_url("https://github.com/fastapi/fastapi/pull/1234") == ("fastapi", "fastapi", 1234)
    assert parse_pr_url("https://github.com/fastapi/fastapi/pull/1234/files?diff=unified#top") == (
        "fastapi",
        "fastapi",
        1234,
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com/a/b/pull/1",
        "https://github.com/fastapi/fastapi",
        "https://github.com/../repo/pull/1",
        "https://github.com/owner/repo/pull/0",
        "not-a-url",
    ],
)
def test_parse_pr_url_invalid(bad_url: str):
    with pytest.raises(ValueError):
        parse_pr_url(bad_url)


@pytest.mark.asyncio
async def test_fetch_pr_data_truncates_oversized_diff():
    big_diff = "a" * 200

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text=big_diff)
        return httpx.Response(200, json={"title": "Big PR"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        data = await fetch_pr_data("https://github.com/o/r/pull/1", client=client, max_diff_chars=50)
    assert data.title == "Big PR"
    assert data.truncated is True
    assert len(data.diff) == 50


@pytest.mark.asyncio
async def test_fetch_pr_data_raises_on_404():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubFetchError, match="404"):
            await fetch_pr_data("https://github.com/o/r/pull/999", client=client)


@pytest.mark.asyncio
async def test_fetch_pr_data_raises_on_rate_limit():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "API rate limit exceeded"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubFetchError, match="rate limit"):
            await fetch_pr_data("https://github.com/o/r/pull/1", client=client)


@pytest.mark.asyncio
async def test_fetch_pr_data_handles_null_title_and_transport_error():
    def null_title_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text="+ x = 1")
        return httpx.Response(200, json={"title": None})

    async with httpx.AsyncClient(transport=httpx.MockTransport(null_title_handler)) as client:
        data = await fetch_pr_data("https://github.com/o/r/pull/1", client=client)
    assert data.title == "PR #1"

    def error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(error_handler)) as client:
        with pytest.raises(GitHubFetchError, match="network down"):
            await fetch_pr_data("https://github.com/o/r/pull/1", client=client)


@pytest.mark.asyncio
async def test_fetch_pr_data_extracts_clone_url_and_shas():
    meta = {
        "title": "Add feature",
        "head": {
            "sha": "abc123",
            "repo": {"clone_url": "https://github.com/fork-owner/r.git"},
        },
        "base": {
            "sha": "def456",
            "repo": {"clone_url": "https://github.com/o/r.git"},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text="+ x = 1")
        return httpx.Response(200, json=meta)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        data = await fetch_pr_data("https://github.com/o/r/pull/42", client=client)

    assert data.clone_url == "https://github.com/fork-owner/r.git"
    assert data.head_sha == "abc123"
    assert data.base_sha == "def456"


@pytest.mark.asyncio
async def test_fetch_pr_data_deleted_fork_falls_back_to_base_clone_url():
    meta = {
        "title": "PR from deleted fork",
        "head": {"sha": "abc123", "repo": None},
        "base": {
            "sha": "def456",
            "repo": {"clone_url": "https://github.com/o/r.git"},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, text="+ x = 1")
        return httpx.Response(200, json=meta)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        data = await fetch_pr_data("https://github.com/o/r/pull/43", client=client)

    assert data.clone_url == "https://github.com/o/r.git"
    assert data.head_sha == "abc123"
    assert data.base_sha == "def456"
