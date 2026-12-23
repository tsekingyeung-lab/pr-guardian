from typing import Literal

from app.github_client import PRData

SECURITY_KEYWORDS: tuple[str, ...] = (
    "auth",
    "token",
    "password",
    "secret",
    "sql",
    "query",
    "execute",
    "eval",
    "exec",
    "subprocess",
    "os.system",
    "pickle",
    "yaml.load",
    "crypto",
    "hmac",
    "jwt",
    "oauth",
    "permission",
    "chmod",
    "path",
    "xml",
    "ssrf",
    "redirect",
)

SMALL_DIFF_THRESHOLD = 2_000


def select_reviewer_tier(
    pr: PRData,
    role: Literal["correctness", "security"],
) -> tuple[Literal["fast", "strong"], str]:
    """Select LLM tier ('fast' or 'strong') and reason for a reviewer role."""
    if role == "security":
        return ("strong", "security_reviewer_always_strong")

    if len(pr.diff) >= SMALL_DIFF_THRESHOLD:
        return ("strong", "diff_size_above_threshold")

    title_lower = pr.title.lower()
    diff_lower = pr.diff.lower()
    for keyword in SECURITY_KEYWORDS:
        if keyword in title_lower or keyword in diff_lower:
            return ("strong", "security_keyword_detected")

    return ("fast", "small_low_risk_diff")
