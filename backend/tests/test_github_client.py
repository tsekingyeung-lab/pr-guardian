import httpx
import pytest
from app.github_client import GitHubFetchError, fetch_pr_data, parse_pr_url


def test_parse_pr_url_valid():
    assert parse_pr_url("https://github.com/fastapi/fastapi/pull/1234") == ("fastapi", "fastapi", 1234)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com/a/b/pull/1",
        "https://github.com/fastapi/fastapi",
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
        with pytest.raises(GitHubFetchError, match="403"):
            await fetch_pr_data("https://github.com/o/r/pull/1", client=client)
