import re

import httpx
from pydantic import BaseModel

_PR_URL_RE = re.compile(
    r"^https?://github\.com/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pull/(\d+)(?:[/?#].*)?$"
)


class GitHubFetchError(Exception):
    """Raised when fetching PR metadata or diff from GitHub fails."""


class PRData(BaseModel):
    owner: str
    repo: str
    number: int
    title: str
    diff: str
    truncated: bool = False
    clone_url: str | None = None
    head_sha: str | None = None
    base_sha: str | None = None


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Parse a public GitHub PR URL into (owner, repo, number)."""
    match = _PR_URL_RE.match(url.strip())
    if not match:
        raise ValueError(f"Invalid GitHub PR URL: {url}")
    owner, repo, num_str = match.groups()
    number = int(num_str)
    if owner in {".", ".."} or repo in {".", ".."} or number <= 0:
        raise ValueError(f"Invalid GitHub PR URL: {url}")
    return owner, repo, number


def _format_http_error(resp: httpx.Response, context: str) -> str:
    code = resp.status_code
    if code == 404:
        return f"GitHub PR not found (404) while fetching {context}. Ensure the repo is public."
    if code in (403, 429):
        retry = resp.headers.get("Retry-After") or resp.headers.get("X-RateLimit-Reset")
        hint = f" (retry/reset: {retry})" if retry else ""
        return f"GitHub API rate limit exceeded ({code}) while fetching {context}{hint}."
    if code == 406:
        return f"GitHub PR diff exceeds API size limit (406) while fetching {context}."
    return f"GitHub API error {code} while fetching {context}."


async def fetch_pr_data(
    url: str,
    client: httpx.AsyncClient | None = None,
    max_diff_chars: int = 100_000,
) -> PRData:
    """Fetch PR metadata and streamed unified diff from the GitHub REST API."""
    owner, repo, number = parse_pr_url(url)
    api_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}"

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            headers={"User-Agent": "pr-guardian/0.1"},
        )

    try:
        try:
            meta_resp = await client.get(
                api_url, headers={"Accept": "application/vnd.github.v3+json"}
            )
            if meta_resp.status_code >= 400:
                raise GitHubFetchError(_format_http_error(meta_resp, "PR metadata"))
            meta_json = meta_resp.json()
        except httpx.HTTPError as exc:
            raise GitHubFetchError(f"Network error fetching PR metadata: {exc}") from exc
        except ValueError as exc:
            raise GitHubFetchError(f"Invalid JSON in GitHub PR metadata: {exc}") from exc

        chunks: list[str] = []
        total_chars = 0
        truncated = False
        try:
            async with client.stream(
                "GET", api_url, headers={"Accept": "application/vnd.github.v3.diff"}
            ) as diff_resp:
                if diff_resp.status_code >= 400:
                    await diff_resp.aread()
                    raise GitHubFetchError(_format_http_error(diff_resp, "PR diff"))
                async for text_chunk in diff_resp.aiter_text():
                    remaining = max_diff_chars - total_chars
                    if len(text_chunk) > remaining:
                        chunks.append(text_chunk[:remaining])
                        truncated = True
                        break
                    chunks.append(text_chunk)
                    total_chars += len(text_chunk)
        except httpx.HTTPError as exc:
            raise GitHubFetchError(f"Network error fetching PR diff: {exc}") from exc
    finally:
        if owns_client:
            await client.aclose()

    head = meta_json.get("head") if isinstance(meta_json.get("head"), dict) else {}
    base = meta_json.get("base") if isinstance(meta_json.get("base"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
    clone_url = head_repo.get("clone_url") or base_repo.get("clone_url")
    head_sha = head.get("sha")
    base_sha = base.get("sha")

    return PRData(
        owner=owner,
        repo=repo,
        number=number,
        title=meta_json.get("title") or f"PR #{number}",
        diff="".join(chunks),
        truncated=truncated,
        clone_url=clone_url,
        head_sha=head_sha,
        base_sha=base_sha,
    )
