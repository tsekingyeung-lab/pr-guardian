from pathlib import Path

from app.context.ast_extractor import extract_ast_context


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_extracts_modified_function_class_and_method(tmp_path: Path):
    _write(
        tmp_path / "app" / "service.py",
        "\n".join(
            [
                "def compute_total(price: float, qty: int) -> float:",
                "    subtotal = price * qty",
                "    return subtotal",
                "",
                "",
                "class OrderProcessor:",
                "    tax_rate = 0.08",
                "",
                "    def apply_tax(self, amount: float) -> float:",
                "        return amount * (1 + self.tax_rate)",
                "",
            ]
        ),
    )

    diff = "\n".join(
        [
            "diff --git a/app/service.py b/app/service.py",
            "--- a/app/service.py",
            "+++ b/app/service.py",
            "@@ -1,3 +1,3 @@",
            " def compute_total(price: float, qty: int) -> float:",
            "-    subtotal = price * qty",
            "+    subtotal = price * qty",
            "     return subtotal",
            "@@ -6,5 +6,5 @@",
            " class OrderProcessor:",
            "-    tax_rate = 0.05",
            "+    tax_rate = 0.08",
            " ",
            "     def apply_tax(self, amount: float) -> float:",
            "-        return amount * self.tax_rate",
            "+        return amount * (1 + self.tax_rate)",
        ]
    )

    ctx = extract_ast_context(tmp_path, diff)
    assert ctx.error is None
    assert ctx.truncated is False

    by_key = {(s.symbol_name, s.kind): s for s in ctx.modified_symbols}
    assert ("compute_total", "function") in by_key
    assert ("OrderProcessor", "class") in by_key
    assert ("apply_tax", "method") in by_key

    fn = by_key[("compute_total", "function")]
    assert fn.file_path == "app/service.py"
    assert fn.start_line == 1
    assert fn.end_line == 3
    assert "def compute_total" in fn.source

    method = by_key[("apply_tax", "method")]
    assert method.start_line == 9
    assert method.end_line == 10
    assert "def apply_tax" in method.source

    expected_chars = (
        sum(len(s.source) for s in ctx.modified_symbols)
        + sum(len(c.snippet) for c in ctx.callers)
        + sum(len(t.excerpt) for t in ctx.related_tests)
    )
    assert ctx.total_chars == expected_chars


def test_deduplicates_multiple_modified_lines_in_same_symbol(tmp_path: Path):
    _write(
        tmp_path / "pkg" / "math_ops.py",
        "\n".join(
            [
                "def calculate(x: int) -> int:",
                "    a = x + 1",
                "    b = a * 2",
                "    return b",
                "",
            ]
        ),
    )
    diff = "\n".join(
        [
            "diff --git a/pkg/math_ops.py b/pkg/math_ops.py",
            "--- a/pkg/math_ops.py",
            "+++ b/pkg/math_ops.py",
            "@@ -1,4 +1,4 @@",
            " def calculate(x: int) -> int:",
            "-    a = x",
            "+    a = x + 1",
            "-    b = a",
            "+    b = a * 2",
            "     return b",
        ]
    )

    ctx = extract_ast_context(tmp_path, diff)
    assert len(ctx.modified_symbols) == 1
    assert ctx.modified_symbols[0].symbol_name == "calculate"


def test_cross_file_callers_capped_at_five_and_skips_ignored_dirs(tmp_path: Path):
    _write(
        tmp_path / "core" / "calc.py",
        "def target_fn(x):\n    return target_fn(x - 1) if x > 0 else 0\n",
    )

    # Create 7 cross-file callers
    for i in range(7):
        _write(
            tmp_path / "callers" / f"caller_{i}.py",
            f"from core.calc import target_fn\n\ndef run_{i}():\n    return target_fn({i})\n",
        )

    # Ignored directories should never be scanned
    for ignored in (".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"):
        _write(tmp_path / ignored / "noise.py", "target_fn(999)\n")

    diff = "\n".join(
        [
            "diff --git a/core/calc.py b/core/calc.py",
            "--- a/core/calc.py",
            "+++ b/core/calc.py",
            "@@ -1,2 +1,2 @@",
            " def target_fn(x):",
            "-    return 0",
            "+    return target_fn(x - 1) if x > 0 else 0",
        ]
    )

    ctx = extract_ast_context(tmp_path, diff)
    assert len(ctx.callers) == 5
    for caller in ctx.callers:
        assert caller.symbol_name == "target_fn"
        assert caller.file_path.startswith("callers/")
        for ignored in (".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"):
            assert ignored not in caller.file_path


def test_detects_related_test_files_by_name_and_symbol_reference(tmp_path: Path):
    _write(tmp_path / "app" / "billing.py", "def charge_card(amount):\n    return amount\n")
    _write(tmp_path / "tests" / "test_billing.py", "def test_placeholder():\n    assert True\n")
    _write(
        tmp_path / "tests" / "billing_test.py",
        "def test_other():\n    assert True\n",
    )
    _write(
        tmp_path / "tests" / "test_integration.py",
        "from app.billing import charge_card\n\ndef test_flow():\n    assert charge_card(10) == 10\n",
    )
    _write(tmp_path / "tests" / "test_unrelated.py", "def test_unrelated():\n    assert 1 == 1\n")

    diff = "\n".join(
        [
            "diff --git a/app/billing.py b/app/billing.py",
            "--- a/app/billing.py",
            "+++ b/app/billing.py",
            "@@ -1,2 +1,2 @@",
            " def charge_card(amount):",
            "-    return 0",
            "+    return amount",
        ]
    )

    ctx = extract_ast_context(tmp_path, diff)
    test_paths = {t.file_path for t in ctx.related_tests}
    assert "tests/test_billing.py" in test_paths
    assert "tests/billing_test.py" in test_paths
    assert "tests/test_integration.py" in test_paths
    assert "tests/test_unrelated.py" not in test_paths

    for t in ctx.related_tests:
        assert t.reason
        assert t.excerpt


def test_enforces_small_char_budget_and_sets_truncated(tmp_path: Path):
    big_body = "\n".join(f"    x_{i} = {i}  # padding line for budget testing" for i in range(40))
    _write(tmp_path / "app" / "big.py", f"def big_fn():\n{big_body}\n    return x_0\n")
    _write(tmp_path / "app" / "user.py", "from app.big import big_fn\nres = big_fn()\n")
    _write(tmp_path / "tests" / "test_big.py", "from app.big import big_fn\ndef test_big(): big_fn()\n")

    diff = "\n".join(
        [
            "diff --git a/app/big.py b/app/big.py",
            "--- a/app/big.py",
            "+++ b/app/big.py",
            "@@ -1,3 +1,3 @@",
            " def big_fn():",
            "-    x_0 = 999",
            "+    x_0 = 0  # padding line for budget testing",
        ]
    )

    budget = 250
    ctx = extract_ast_context(tmp_path, diff, max_chars=budget)
    assert ctx.truncated is True
    assert ctx.total_chars <= budget
    actual_chars = (
        sum(len(s.source) for s in ctx.modified_symbols)
        + sum(len(c.snippet) for c in ctx.callers)
        + sum(len(t.excerpt) for t in ctx.related_tests)
    )
    assert ctx.total_chars == actual_chars


def test_non_python_diff_returns_empty_context(tmp_path: Path):
    _write(tmp_path / "README.md", "# Hello\n")
    diff = "\n".join(
        [
            "diff --git a/README.md b/README.md",
            "--- a/README.md",
            "+++ b/README.md",
            "@@ -1 +1 @@",
            "-# Old",
            "+# Hello",
        ]
    )

    ctx = extract_ast_context(tmp_path, diff)
    assert ctx.modified_symbols == []
    assert ctx.callers == []
    assert ctx.related_tests == []
    assert ctx.total_chars == 0
    assert ctx.truncated is False
    assert ctx.error is None


def test_path_traversal_in_diff_is_ignored(tmp_path: Path):
    secret = tmp_path.parent / f"{tmp_path.name}_secret.py"
    secret.write_text("def secret_fn():\n    return 'top-secret'\n", encoding="utf-8")
    try:
        diff = "\n".join(
            [
                f"diff --git a/../{secret.name} b/../{secret.name}",
                f"--- a/../{secret.name}",
                f"+++ b/../{secret.name}",
                "@@ -1,2 +1,2 @@",
                " def secret_fn():",
                "-    return 'old'",
                "+    return 'top-secret'",
            ]
        )
        ctx = extract_ast_context(tmp_path, diff)
        assert ctx.modified_symbols == []
    finally:
        secret.unlink(missing_ok=True)


def test_missing_repo_dir_sets_error(tmp_path: Path):
    missing = tmp_path / "does-not-exist"
    ctx = extract_ast_context(missing, "+++ b/a.py\n@@ -1 +1 @@\n+x = 1\n")
    assert ctx.error is not None
    assert ctx.modified_symbols == []
