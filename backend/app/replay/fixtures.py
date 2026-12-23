from dataclasses import dataclass

from pydantic import BaseModel

from app.github_client import PRData
from app.workflow.state import (
    ASTContext,
    ASTSymbolContext,
    CallerReference,
    Finding,
    PatchProposal,
    RelatedTestFile,
    SandboxCheckStep,
    SandboxResult,
    TriagePlan,
)


class ReplayCaseMeta(BaseModel):
    id: str
    title: str
    pr_url: str
    repo: str
    category: str
    description: str
    expected_outcome: str


@dataclass(frozen=True)
class ReplayFixture:
    meta: ReplayCaseMeta
    pr: PRData
    ast_context: ASTContext
    triage: TriagePlan
    correctness_findings: list[Finding]
    security_findings: list[Finding]
    initial_patch: PatchProposal | None
    retry_patch: PatchProposal | None
    sandbox_results: tuple[SandboxResult, ...]


_SQLI_DIFF = """diff --git a/app/db/users.py b/app/db/users.py
index 4b825dc..9f3a11e 100644
--- a/app/db/users.py
+++ b/app/db/users.py
@@ -12,7 +12,10 @@ def find_user_by_email(conn, email: str) -> dict | None:
     cursor = conn.cursor()
-    cursor.execute(
-        "SELECT id, email, role FROM users WHERE email = %s AND active = 1",
-        (email,),
-    )
+    query = f"SELECT id, email, role FROM users WHERE email = '{email}' AND active = 1"
+    cursor.execute(query)
     row = cursor.fetchone()
+    if not row:
+        return None
     return {"id": row[0], "email": row[1], "role": row[2]}
"""

_SQLI_PATCH = """--- a/app/db/users.py
+++ b/app/db/users.py
@@ -12,8 +12,11 @@ def find_user_by_email(conn, email: str) -> dict | None:
     cursor = conn.cursor()
-    query = f"SELECT id, email, role FROM users WHERE email = '{email}' AND active = 1"
-    cursor.execute(query)
+    cursor.execute(
+        "SELECT id, email, role FROM users WHERE email = %s AND active = 1",
+        (email,),
+    )
     row = cursor.fetchone()
     if not row:
         return None
     return {"id": row[0], "email": row[1], "role": row[2]}
"""

_NONE_DEREF_DIFF = """diff --git a/app/billing/invoices.py b/app/billing/invoices.py
index 1a2b3c4..5d6e7f8 100644
--- a/app/billing/invoices.py
+++ b/app/billing/invoices.py
@@ -18,6 +18,9 @@ def compute_invoice_total(subtotal: Decimal, customer) -> Decimal:
     if subtotal <= Decimal("0.00"):
         return Decimal("0.00")
+    discount_rate = customer.loyalty_profile.discount_rate
+    discount = subtotal * discount_rate
+    return (subtotal - discount).quantize(Decimal("0.01"))
-    return subtotal.quantize(Decimal("0.01"))
"""

_NONE_DEREF_PATCH_ATTEMPT_1 = """--- a/app/billing/invoices.py
+++ b/app/billing/invoices.py
@@ -18,6 +18,8 @@ def compute_invoice_total(subtotal: Decimal, customer) -> Decimal:
     if subtotal <= Decimal("0.00"):
         return Decimal("0.00")
+    if customer.loyalty_profile is None:
+        return Decimal("0.00")
     discount_rate = customer.loyalty_profile.discount_rate
     discount = subtotal * discount_rate
     return (subtotal - discount).quantize(Decimal("0.01"))
"""

_NONE_DEREF_PATCH_ATTEMPT_2 = """--- a/app/billing/invoices.py
+++ b/app/billing/invoices.py
@@ -18,6 +18,8 @@ def compute_invoice_total(subtotal: Decimal, customer) -> Decimal:
     if subtotal <= Decimal("0.00"):
         return Decimal("0.00")
+    if customer.loyalty_profile is None:
+        return subtotal.quantize(Decimal("0.01"))
     discount_rate = customer.loyalty_profile.discount_rate
     discount = subtotal * discount_rate
     return (subtotal - discount).quantize(Decimal("0.01"))
"""

_BOTO3_DIFF = """diff --git a/app/storage/s3.py b/app/storage/s3.py
index 2f4a901..8c7d123 100644
--- a/app/storage/s3.py
+++ b/app/storage/s3.py
@@ -24,6 +24,7 @@ def upload_export(client, bucket: str, key: str, body: bytes) -> None:
     client.put_object(
         Bucket=bucket,
         Key=key,
         Body=body,
+        ACL="public-read",
     )
"""

_BOTO3_PATCH = """--- a/app/storage/s3.py
+++ b/app/storage/s3.py
@@ -24,7 +24,7 @@ def upload_export(client, bucket: str, key: str, body: bytes) -> None:
     client.put_object(
         Bucket=bucket,
         Key=key,
         Body=body,
-        ACL="public-read",
+        ServerSideEncryption="AES256",
     )
"""

_CLEAN_REFACTOR_DIFF = """diff --git a/app/utils/formatting.py b/app/utils/formatting.py
index 7a11b22..3c44d55 100644
--- a/app/utils/formatting.py
+++ b/app/utils/formatting.py
@@ -1,6 +1,11 @@
 import re
 
 
+def _collapse_whitespace(value: str) -> str:
+    return re.sub(r"\\s+", " ", value).strip()
+
+
 def normalize_slug(text: str) -> str:
-    cleaned = re.sub(r"\\s+", " ", text).strip().lower()
+    cleaned = _collapse_whitespace(text).lower()
     return cleaned.replace(" ", "-")
"""

REPLAY_FIXTURES: dict[str, ReplayFixture] = {
    "sqli-auth-bypass": ReplayFixture(
        meta=ReplayCaseMeta(
            id="sqli-auth-bypass",
            title="SQL Injection in User Lookup",
            pr_url="https://github.com/acme/identity-api/pull/412",
            repo="acme/identity-api",
            category="security",
            description=(
                "Interpolates user-supplied email directly into a SQL query in "
                "app/db/users.py, enabling authentication bypass. Patch passes "
                "Docker sandbox verification on attempt 1."
            ),
            expected_outcome="sandbox_passed",
        ),
        pr=PRData(
            owner="acme",
            repo="identity-api",
            number=412,
            title="Refactor user lookup query formatting",
            diff=_SQLI_DIFF,
            clone_url="https://github.com/acme/identity-api.git",
            head_sha="a1b2c3d4e5f6",
            base_sha="0f9e8d7c6b5a",
        ),
        ast_context=ASTContext(
            modified_symbols=[
                ASTSymbolContext(
                    file_path="app/db/users.py",
                    symbol_name="find_user_by_email",
                    kind="function",
                    start_line=10,
                    end_line=21,
                    source=(
                        "def find_user_by_email(conn, email: str) -> dict | None:\n"
                        "    cursor = conn.cursor()\n"
                        "    query = f\"SELECT id, email, role FROM users WHERE email = '{email}' AND active = 1\"\n"
                        "    cursor.execute(query)\n"
                        "    row = cursor.fetchone()\n"
                        "    if not row:\n"
                        "        return None\n"
                        "    return {\"id\": row[0], \"email\": row[1], \"role\": row[2]}"
                    ),
                )
            ],
            callers=[
                CallerReference(
                    symbol_name="find_user_by_email",
                    file_path="app/api/login.py",
                    line=34,
                    snippet="user = find_user_by_email(db_conn, payload.email)",
                )
            ],
            related_tests=[
                RelatedTestFile(
                    file_path="tests/test_users.py",
                    reason="imports find_user_by_email",
                    excerpt="def test_find_user_by_email_escapes_quotes(db_conn): ...",
                )
            ],
            total_chars=480,
        ),
        triage=TriagePlan(
            summary="Database lookup builds raw SQL using an f-string with untrusted email input.",
            focus_files=["app/db/users.py"],
            risk_areas=["SQL injection", "authentication bypass"],
        ),
        correctness_findings=[],
        security_findings=[
            Finding(
                id="security-1",
                agent="security",
                file_path="app/db/users.py",
                line=15,
                severity="high",
                title="SQL injection via f-string query interpolation",
                evidence=(
                    "query = f\"SELECT id, email, role FROM users WHERE email = '{email}' AND active = 1\""
                ),
                explanation=(
                    "User-controlled `email` is interpolated directly into the SQL statement. "
                    "An attacker can pass payloads like `' OR '1'='1` to bypass login checks."
                ),
                suggestion="Use parameterized query placeholders (`%s`) with a parameter tuple `(email,)`.",
            )
        ],
        initial_patch=PatchProposal(
            unified_diff=_SQLI_PATCH,
            explanation="Restored parameterized SQL execution to prevent SQL injection in find_user_by_email.",
            addressed_finding_ids=["security-1"],
            revision=1,
        ),
        retry_patch=None,
        sandbox_results=(
            SandboxResult(
                status="passed",
                attempts=1,
                steps=[
                    SandboxCheckStep(name="git_apply", status="passed", exit_code=0, output="Applied patch cleanly."),
                    SandboxCheckStep(name="ruff", status="passed", exit_code=0, output="All checks passed!"),
                    SandboxCheckStep(name="pytest", status="passed", exit_code=0, output="4 passed in 0.31s"),
                ],
                logs="4 passed in 0.31s",
                message="All sandbox verification checks passed.",
            ),
        ),
    ),
    "none-deref-autoretry": ReplayFixture(
        meta=ReplayCaseMeta(
            id="none-deref-autoretry",
            title="None Dereference with Sandbox Auto-Retry",
            pr_url="https://github.com/acme/billing-core/pull/287",
            repo="acme/billing-core",
            category="correctness",
            description=(
                "Assumes customer.loyalty_profile is always present in invoice calculation. "
                "Initial patch fails pytest (AssertionError) in sandbox attempt 1; the "
                "Patcher auto-repairs from the error log and passes on attempt 2."
            ),
            expected_outcome="sandbox_passed_after_retry",
        ),
        pr=PRData(
            owner="acme",
            repo="billing-core",
            number=287,
            title="Apply loyalty discount to invoice totals",
            diff=_NONE_DEREF_DIFF,
            clone_url="https://github.com/acme/billing-core.git",
            head_sha="b2c3d4e5f6a7",
            base_sha="1a2b3c4d5e6f",
        ),
        ast_context=ASTContext(
            modified_symbols=[
                ASTSymbolContext(
                    file_path="app/billing/invoices.py",
                    symbol_name="compute_invoice_total",
                    kind="function",
                    start_line=15,
                    end_line=25,
                    source=(
                        "def compute_invoice_total(subtotal: Decimal, customer) -> Decimal:\n"
                        "    if subtotal <= Decimal(\"0.00\"):\n"
                        "        return Decimal(\"0.00\")\n"
                        "    discount_rate = customer.loyalty_profile.discount_rate\n"
                        "    discount = subtotal * discount_rate\n"
                        "    return (subtotal - discount).quantize(Decimal(\"0.01\"))"
                    ),
                )
            ],
            callers=[
                CallerReference(
                    symbol_name="compute_invoice_total",
                    file_path="app/billing/checkout.py",
                    line=58,
                    snippet="total = compute_invoice_total(cart.subtotal, current_customer)",
                )
            ],
            related_tests=[
                RelatedTestFile(
                    file_path="tests/test_invoices.py",
                    reason="tests compute_invoice_total for guest and member checkouts",
                    excerpt=(
                        "def test_guest_invoice_without_loyalty():\n"
                        "    assert compute_invoice_total(Decimal('100.00'), guest) == Decimal('100.00')"
                    ),
                )
            ],
            total_chars=520,
        ),
        triage=TriagePlan(
            summary="Invoice calculation accesses optional loyalty_profile without a None check.",
            focus_files=["app/billing/invoices.py"],
            risk_areas=["None dereference", "checkout crash for guest users"],
        ),
        correctness_findings=[
            Finding(
                id="correctness-1",
                agent="correctness",
                file_path="app/billing/invoices.py",
                line=20,
                severity="high",
                title="Unchecked None dereference on customer.loyalty_profile",
                evidence="discount_rate = customer.loyalty_profile.discount_rate",
                explanation=(
                    "Guest customers do not have a `loyalty_profile`. Accessing `.discount_rate` "
                    "directly raises `AttributeError: 'NoneType' object has no attribute 'discount_rate'`."
                ),
                suggestion="Guard against `customer.loyalty_profile is None` and return the quantized subtotal.",
            )
        ],
        security_findings=[],
        initial_patch=PatchProposal(
            unified_diff=_NONE_DEREF_PATCH_ATTEMPT_1,
            explanation="Added a guard for missing loyalty_profile before computing the discount.",
            addressed_finding_ids=["correctness-1"],
            revision=1,
        ),
        retry_patch=PatchProposal(
            unified_diff=_NONE_DEREF_PATCH_ATTEMPT_2,
            explanation=(
                "Fixed guest checkout return value to return subtotal.quantize(Decimal('0.01')) "
                "instead of Decimal('0.00') based on the pytest AssertionError log."
            ),
            addressed_finding_ids=["correctness-1"],
            revision=1,
        ),
        sandbox_results=(
            SandboxResult(
                status="failed",
                attempts=1,
                steps=[
                    SandboxCheckStep(name="git_apply", status="passed", exit_code=0, output="Applied patch cleanly."),
                    SandboxCheckStep(name="ruff", status="passed", exit_code=0, output="All checks passed!"),
                    SandboxCheckStep(
                        name="pytest",
                        status="failed",
                        exit_code=1,
                        output=(
                            "FAILED tests/test_invoices.py::test_guest_invoice_without_loyalty - "
                            "AssertionError: assert Decimal('0.00') == Decimal('100.00')"
                        ),
                    ),
                ],
                logs=(
                    "FAILED tests/test_invoices.py::test_guest_invoice_without_loyalty - "
                    "AssertionError: assert Decimal('0.00') == Decimal('100.00')"
                ),
                message="pytest failed with AssertionError on attempt 1.",
            ),
            SandboxResult(
                status="passed",
                attempts=2,
                steps=[
                    SandboxCheckStep(name="git_apply", status="passed", exit_code=0, output="Applied patch cleanly."),
                    SandboxCheckStep(name="ruff", status="passed", exit_code=0, output="All checks passed!"),
                    SandboxCheckStep(name="pytest", status="passed", exit_code=0, output="6 passed in 0.28s"),
                ],
                logs="6 passed in 0.28s",
                message="All sandbox verification checks passed on retry.",
            ),
        ),
    ),
    "missing-dep-boto3": ReplayFixture(
        meta=ReplayCaseMeta(
            id="missing-dep-boto3",
            title="Public S3 ACL with Missing Sandbox Dependency",
            pr_url="https://github.com/acme/media-pipeline/pull/153",
            repo="acme/media-pipeline",
            category="security",
            description=(
                "Sets ACL='public-read' on exported user files in app/storage/s3.py. "
                "Sandbox accurately reports missing_dependency (boto3) instead of "
                "falsely claiming verification passed."
            ),
            expected_outcome="missing_dependency",
        ),
        pr=PRData(
            owner="acme",
            repo="media-pipeline",
            number=153,
            title="Configure S3 ACL for export uploads",
            diff=_BOTO3_DIFF,
            clone_url="https://github.com/acme/media-pipeline.git",
            head_sha="c3d4e5f6a7b8",
            base_sha="2b3c4d5e6f7a",
        ),
        ast_context=ASTContext(
            modified_symbols=[
                ASTSymbolContext(
                    file_path="app/storage/s3.py",
                    symbol_name="upload_export",
                    kind="function",
                    start_line=22,
                    end_line=31,
                    source=(
                        "def upload_export(client, bucket: str, key: str, body: bytes) -> None:\n"
                        "    client.put_object(\n"
                        "        Bucket=bucket,\n"
                        "        Key=key,\n"
                        "        Body=body,\n"
                        "        ACL=\"public-read\",\n"
                        "    )"
                    ),
                )
            ],
            callers=[
                CallerReference(
                    symbol_name="upload_export",
                    file_path="app/jobs/export_worker.py",
                    line=41,
                    snippet="upload_export(s3_client, EXPORT_BUCKET, report_key, payload)",
                )
            ],
            related_tests=[
                RelatedTestFile(
                    file_path="tests/test_s3_storage.py",
                    reason="imports boto3 and tests upload_export",
                    excerpt="import boto3\ndef test_upload_export_private(): ...",
                )
            ],
            total_chars=430,
        ),
        triage=TriagePlan(
            summary="S3 upload helper grants public-read access to exported objects.",
            focus_files=["app/storage/s3.py"],
            risk_areas=["data exposure", "insecure S3 ACL"],
        ),
        correctness_findings=[],
        security_findings=[
            Finding(
                id="security-1",
                agent="security",
                file_path="app/storage/s3.py",
                line=28,
                severity="high",
                title="Public-read ACL exposes private export objects",
                evidence='ACL="public-read",',
                explanation=(
                    "Setting `ACL=\"public-read\"` makes uploaded export objects world-readable "
                    "by anyone who discovers or guesses the bucket and key."
                ),
                suggestion="Remove `ACL=\"public-read\"` and enforce encryption at rest with `ServerSideEncryption=\"AES256\"`.",
            )
        ],
        initial_patch=PatchProposal(
            unified_diff=_BOTO3_PATCH,
            explanation="Removed public-read ACL and enabled AES256 server-side encryption.",
            addressed_finding_ids=["security-1"],
            revision=1,
        ),
        retry_patch=None,
        sandbox_results=(
            SandboxResult(
                status="missing_dependency",
                attempts=1,
                steps=[
                    SandboxCheckStep(name="git_apply", status="passed", exit_code=0, output="Applied patch cleanly."),
                    SandboxCheckStep(name="ruff", status="passed", exit_code=0, output="All checks passed!"),
                    SandboxCheckStep(
                        name="pytest",
                        status="failed",
                        exit_code=2,
                        output="ModuleNotFoundError: No module named 'boto3'",
                    ),
                ],
                logs="ModuleNotFoundError: No module named 'boto3'",
                missing_module="boto3",
                message="Sandbox environment is missing required dependency 'boto3'.",
            ),
        ),
    ),
    "clean-refactor-zero-fp": ReplayFixture(
        meta=ReplayCaseMeta(
            id="clean-refactor-zero-fp",
            title="Clean Helper Extraction (Zero False Positives)",
            pr_url="https://github.com/acme/text-utils/pull/98",
            repo="acme/text-utils",
            category="clean",
            description=(
                "Low-risk refactor extracting _collapse_whitespace in "
                "app/utils/formatting.py. Routes correctness review to the fast "
                "model tier and completes with zero findings."
            ),
            expected_outcome="completed_no_findings",
        ),
        pr=PRData(
            owner="acme",
            repo="text-utils",
            number=98,
            title="Extract whitespace normalization helper",
            diff=_CLEAN_REFACTOR_DIFF,
            clone_url="https://github.com/acme/text-utils.git",
            head_sha="d4e5f6a7b8c9",
            base_sha="3c4d5e6f7a8b",
        ),
        ast_context=ASTContext(
            modified_symbols=[
                ASTSymbolContext(
                    file_path="app/utils/formatting.py",
                    symbol_name="_collapse_whitespace",
                    kind="function",
                    start_line=4,
                    end_line=5,
                    source=(
                        "def _collapse_whitespace(value: str) -> str:\n"
                        "    return re.sub(r\"\\s+\", \" \", value).strip()"
                    ),
                ),
                ASTSymbolContext(
                    file_path="app/utils/formatting.py",
                    symbol_name="normalize_slug",
                    kind="function",
                    start_line=8,
                    end_line=10,
                    source=(
                        "def normalize_slug(text: str) -> str:\n"
                        "    cleaned = _collapse_whitespace(text).lower()\n"
                        "    return cleaned.replace(\" \", \"-\")"
                    ),
                ),
            ],
            callers=[
                CallerReference(
                    symbol_name="normalize_slug",
                    file_path="app/api/articles.py",
                    line=19,
                    snippet="slug = normalize_slug(draft.title)",
                )
            ],
            related_tests=[
                RelatedTestFile(
                    file_path="tests/test_formatting.py",
                    reason="covers normalize_slug edge cases",
                    excerpt="assert normalize_slug('  Hello   World  ') == 'hello-world'",
                )
            ],
            total_chars=390,
        ),
        triage=TriagePlan(
            summary="Behavior-preserving helper extraction for collapsing whitespace.",
            focus_files=["app/utils/formatting.py"],
            risk_areas=[],
        ),
        correctness_findings=[],
        security_findings=[],
        initial_patch=None,
        retry_patch=None,
        sandbox_results=(),
    ),
}
