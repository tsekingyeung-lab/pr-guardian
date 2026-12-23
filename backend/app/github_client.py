import re
from typing import Optional

import httpx
from pydantic import BaseModel

_PR_URL_RE = re.compile(r"^https?://github\.com/([^/]+)/([^/]+)/pull/(\d+)(?:/.*)?$")


class GitHubFetchError(Exception):
    """Raised when fetching PR metadata or diff from GitHub fails."""


class PRData(BaseModel):
    owner: str
    repo: str
    number: int
    title: str
    diff: str
    truncated: bool = False


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Parse a public GitHub PR URL into (owner, repo, number)."""
    match = _PR_URL_RE.match(url.strip())
    if not match:
        raise ValueError(f"Invalid GitHub PR URL: {url}")
    owner, repo, num_str = match.groups()
    return owner, repo, int(num_str)


async def fetch_pr_data(
    url: str,
    client: Optional[httpx.AsyncClient] = None,
    max_diff_chars: int = 100_000,
) -> PRData:
    """Fetch PR metadata and unified diff from the GitHub REST API."""
    owner, repo, number = parse_pr_url(url)
    api_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}"

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=15.0, follow_redirects=True)

    try:
        meta_resp = await client.get(api_url, headers={"Accept": "application/vnd.github.v3+json"})
        if meta_resp.status_code >= 400:
            raise GitHubFetchError(
                f"GitHub API error {meta_resp.status_code} fetching PR metadata: {meta_resp.text}"
            )
        meta_json = meta_resp.json()

        diff_resp = await client.get(api_url, headers={"Accept": "application/vnd.github.v3.diff"})
        if diff_resp.status_code >= 400:
            raise GitHubFetchError(
                f"GitHub API error {diff_resp.status_code} fetching PR diff: {diff_resp.text}"
            )
        raw_diff = diff_resp.text
    finally:
        if owns_client:
            await client.aclose()

    truncated = len(raw_diff) > max_diff_chars
    diff_text = raw_diff[:max_diff_chars] if truncated else raw_diff

    return PRData(
        owner=owner,
        repo=repo,
        number=number,
        title=meta_json.get("title", f"PR #{number}"),
        diff=diff_text,
        truncated=truncated,
    )
