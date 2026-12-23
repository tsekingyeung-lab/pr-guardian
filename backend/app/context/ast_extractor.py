import os
import re
from pathlib import Path, PurePosixPath
from typing import Literal

import tree_sitter_python
from app.workflow.state import (
    AST_CONTEXT_CHAR_BUDGET,
    ASTContext,
    ASTSymbolContext,
    CallerReference,
    RelatedTestFile,
)
from tree_sitter import Language, Node, Parser

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}

MAX_CALLERS_PER_SYMBOL = 5
_MAX_SNIPPET_CHARS = 240
_MAX_TEST_EXCERPT_CHARS = 400
_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

_PY_LANGUAGE = Language(tree_sitter_python.language())


def _make_parser() -> Parser:
    return Parser(_PY_LANGUAGE)


def _safe_resolve_file(repo_root: Path, rel_path: str) -> Path | None:
    if not rel_path or "\x00" in rel_path:
        return None
    normalized = rel_path.replace("\\", "/")
    posix = PurePosixPath(normalized)
    if posix.is_absolute() or ".." in posix.parts:
        return None
    if re.match(r"^[A-Za-z]:", normalized):
        return None
    try:
        candidate = (repo_root / normalized).resolve()
        if not candidate.is_relative_to(repo_root) or not candidate.is_file():
            return None
        return candidate
    except OSError:
        return None


def _parse_diff_modified_lines(diff: str) -> dict[str, set[int]]:
    """Map modified .py file paths (POSIX relative) to modified 1-indexed new-file lines."""
    modified: dict[str, set[int]] = {}
    current_file: str | None = None
    new_line: int | None = None

    for raw_line in diff.splitlines():
        if raw_line.startswith("diff --git "):
            current_file = None
            new_line = None
            continue
        if raw_line.startswith("+++ "):
            target = raw_line[4:].strip()
            if target == "/dev/null":
                current_file = None
                new_line = None
                continue
            if target.startswith("b/"):
                target = target[2:]
            target = target.replace("\\", "/")
            if target.endswith(".py"):
                current_file = target
                modified.setdefault(current_file, set())
            else:
                current_file = None
            new_line = None
            continue
        if raw_line.startswith("--- "):
            continue

        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            if current_file is None:
                new_line = None
                continue
            new_start = int(hunk_match.group(1))
            new_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_line = new_start
            if new_count == 0:
                modified[current_file].add(max(new_start, 1))
            continue

        if current_file is None or new_line is None:
            continue

        if raw_line.startswith("\\"):
            # "\ No newline at end of file"
            continue
        if raw_line.startswith("+"):
            modified[current_file].add(new_line)
            new_line += 1
        elif raw_line.startswith("-"):
            # Deletion: attach to current new-file position so enclosing symbol is found.
            modified[current_file].add(max(new_line, 1))
        else:
            new_line += 1

    return modified


def _node_name(node: Node, source_bytes: bytes) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return None
    return source_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8", errors="replace")


def _classify_definition(node: Node) -> Literal["function", "class", "method"]:
    if node.type == "class_definition":
        return "class"
    parent = node.parent
    while parent is not None:
        if parent.type == "class_definition":
            return "method"
        if parent.type == "function_definition":
            return "function"
        parent = parent.parent
    return "function"


def _walk_definitions(node: Node) -> list[tuple[Node, int, int]]:
    """Return (def_node, match_start_line, match_end_line) in pre-order (1-indexed)."""
    results: list[tuple[Node, int, int]] = []
    stack: list[Node] = [node]
    while stack:
        current = stack.pop()
        if current.type in ("function_definition", "class_definition"):
            match_node = (
                current.parent
                if current.parent is not None and current.parent.type == "decorated_definition"
                else current
            )
            results.append(
                (current, match_node.start_point.row + 1, match_node.end_point.row + 1)
            )
        # Push children in reverse so pre-order is preserved.
        children = current.children
        for idx in range(len(children) - 1, -1, -1):
            stack.append(children[idx])
    return results


def _extract_modified_symbols(
    repo_root: Path,
    modified_lines: dict[str, set[int]],
    parser: Parser,
) -> list[ASTSymbolContext]:
    symbols: list[ASTSymbolContext] = []
    seen_keys: set[tuple[str, str, int]] = set()

    for rel_path in sorted(modified_lines):
        lines = modified_lines[rel_path]
        if not lines:
            continue
        file_path = _safe_resolve_file(repo_root, rel_path)
        if file_path is None:
            continue
        try:
            source_bytes = file_path.read_bytes()
        except OSError:
            continue

        tree = parser.parse(source_bytes)
        defs = _walk_definitions(tree.root_node)
        if not defs:
            continue

        for line_no in sorted(lines):
            enclosing = [
                (node, match_start, match_end)
                for node, match_start, match_end in defs
                if match_start <= line_no <= match_end
            ]
            if not enclosing:
                continue
            # Pick the innermost enclosing definition (smallest line span).
            inner_node, _, _ = min(
                enclosing,
                key=lambda item: (item[0].end_point.row - item[0].start_point.row, item[0].end_byte - item[0].start_byte),
            )
            name = _node_name(inner_node, source_bytes)
            if not name:
                continue
            start_line = inner_node.start_point.row + 1
            end_line = inner_node.end_point.row + 1
            key = (rel_path, name, start_line)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            source_text = source_bytes[inner_node.start_byte : inner_node.end_byte].decode(
                "utf-8", errors="replace"
            )
            symbols.append(
                ASTSymbolContext(
                    file_path=rel_path,
                    symbol_name=name,
                    kind=_classify_definition(inner_node),
                    start_line=start_line,
                    end_line=end_line,
                    source=source_text,
                )
            )

    return symbols


def _iter_python_files(repo_root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        root_path = Path(root)
        for filename in sorted(files):
            if not filename.endswith(".py"):
                continue
            abs_path = root_path / filename
            try:
                resolved = abs_path.resolve()
                if not resolved.is_relative_to(repo_root) or not resolved.is_file():
                    continue
                rel_path = resolved.relative_to(repo_root).as_posix()
                found.append((rel_path, resolved))
            except (OSError, ValueError):
                continue
    found.sort(key=lambda item: item[0])
    return found


def _is_test_file(rel_path: str) -> bool:
    posix = PurePosixPath(rel_path)
    name = posix.name
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    if any(part in ("tests", "test") for part in posix.parts[:-1]):
        return True
    return False


def _line_snippet(lines: list[str], line_no: int) -> str:
    if 1 <= line_no <= len(lines):
        snippet = lines[line_no - 1].strip()
    else:
        snippet = ""
    if len(snippet) > _MAX_SNIPPET_CHARS:
        return snippet[:_MAX_SNIPPET_CHARS]
    return snippet


def _collect_call_and_ident_hits(
    node: Node,
    source_bytes: bytes,
    target_names: set[str],
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Walk AST to collect (symbol_name, 1-indexed line) for call nodes and other identifiers."""
    call_hits: list[tuple[str, int]] = []
    ident_hits: list[tuple[str, int]] = []
    call_name_node_ids: set[int] = set()

    stack: list[Node] = [node]
    while stack:
        current = stack.pop()
        if current.type == "call":
            func_node = current.child_by_field_name("function")
            if func_node is not None:
                target_node: Node | None = None
                if func_node.type == "identifier":
                    target_node = func_node
                elif func_node.type == "attribute":
                    target_node = func_node.child_by_field_name("attribute")
                if target_node is not None:
                    text = source_bytes[target_node.start_byte : target_node.end_byte].decode(
                        "utf-8", errors="replace"
                    )
                    if text in target_names:
                        call_hits.append((text, target_node.start_point.row + 1))
                        call_name_node_ids.add(target_node.id)
        elif current.type == "identifier" and current.id not in call_name_node_ids:
            parent = current.parent
            # Skip import/def declaration names when collecting fallback references.
            if parent is not None and parent.type in (
                "function_definition",
                "class_definition",
                "import_from_statement",
                "aliased_import",
                "dotted_name",
            ):
                pass
            else:
                text = source_bytes[current.start_byte : current.end_byte].decode(
                    "utf-8", errors="replace"
                )
                if text in target_names:
                    ident_hits.append((text, current.start_point.row + 1))

        children = current.children
        for idx in range(len(children) - 1, -1, -1):
            stack.append(children[idx])

    return call_hits, ident_hits


def _build_test_excerpt(lines: list[str], hit_line: int | None) -> str:
    if not lines:
        return ""
    if hit_line is not None and 1 <= hit_line <= len(lines):
        start = max(0, hit_line - 3)
        end = min(len(lines), hit_line + 4)
        excerpt = "\n".join(lines[start:end])
    else:
        excerpt = "\n".join(lines[:10])
    if len(excerpt) > _MAX_TEST_EXCERPT_CHARS:
        return excerpt[:_MAX_TEST_EXCERPT_CHARS]
    return excerpt


def _find_callers_and_tests(
    repo_root: Path,
    modified_files: set[str],
    symbols: list[ASTSymbolContext],
    parser: Parser,
) -> tuple[list[CallerReference], list[RelatedTestFile]]:
    target_names = {sym.symbol_name for sym in symbols}
    def_spans: dict[str, list[tuple[str, int, int]]] = {}
    for sym in symbols:
        def_spans.setdefault(sym.symbol_name, []).append(
            (sym.file_path, sym.start_line, sym.end_line)
        )

    modified_stems = {
        PurePosixPath(rel).stem
        for rel in modified_files
        if not _is_test_file(rel) and PurePosixPath(rel).stem not in {"__init__", "conftest"}
    }

    py_files = _iter_python_files(repo_root)
    call_candidates: dict[str, list[tuple[int, CallerReference]]] = {name: [] for name in target_names}
    ident_candidates: dict[str, list[tuple[int, CallerReference]]] = {name: [] for name in target_names}
    seen_caller_keys: set[tuple[str, str, int]] = set()
    related_tests: list[RelatedTestFile] = []

    def _is_inside_defining_symbol(symbol_name: str, file_path: str, line_no: int) -> bool:
        for def_file, start, end in def_spans.get(symbol_name, ()):
            if file_path == def_file and start <= line_no <= end:
                return True
        return False

    for rel_path, abs_path in py_files:
        is_test = _is_test_file(rel_path)
        stem_match = False
        matched_mod_files: list[str] = []
        if is_test:
            file_name = PurePosixPath(rel_path).name
            for mod_rel in sorted(modified_files):
                if _is_test_file(mod_rel):
                    continue
                stem = PurePosixPath(mod_rel).stem
                if stem in modified_stems and file_name in (f"test_{stem}.py", f"{stem}_test.py"):
                    stem_match = True
                    matched_mod_files.append(mod_rel)

        # Skip parsing non-test files if there are no modified symbols to search for.
        if not target_names and not stem_match:
            continue

        try:
            source_bytes = abs_path.read_bytes()
        except OSError:
            continue
        source_text = source_bytes.decode("utf-8", errors="replace")
        lines = source_text.splitlines()

        matched_test_symbols: list[str] = []
        first_test_hit_line: int | None = None

        if target_names:
            tree = parser.parse(source_bytes)
            call_hits, ident_hits = _collect_call_and_ident_hits(
                tree.root_node, source_bytes, target_names
            )

            # Priority: cross-file non-test (0), same-file non-test (1), test file (2)
            def _priority(sym_name: str) -> int:
                is_cross = any(sym_file != rel_path for sym_file, _, _ in def_spans.get(sym_name, ()))
                if is_test:
                    return 2
                return 0 if is_cross else 1

            for sym_name, line_no in call_hits:
                if is_test:
                    if sym_name not in matched_test_symbols:
                        matched_test_symbols.append(sym_name)
                    if first_test_hit_line is None or line_no < first_test_hit_line:
                        first_test_hit_line = line_no
                if _is_inside_defining_symbol(sym_name, rel_path, line_no):
                    continue
                key = (sym_name, rel_path, line_no)
                if key in seen_caller_keys:
                    continue
                seen_caller_keys.add(key)
                call_candidates[sym_name].append(
                    (
                        _priority(sym_name),
                        CallerReference(
                            symbol_name=sym_name,
                            file_path=rel_path,
                            line=line_no,
                            snippet=_line_snippet(lines, line_no),
                        ),
                    )
                )

            for sym_name, line_no in ident_hits:
                if is_test:
                    if sym_name not in matched_test_symbols:
                        matched_test_symbols.append(sym_name)
                    if first_test_hit_line is None or line_no < first_test_hit_line:
                        first_test_hit_line = line_no
                if _is_inside_defining_symbol(sym_name, rel_path, line_no):
                    continue
                key = (sym_name, rel_path, line_no)
                if key in seen_caller_keys:
                    continue
                seen_caller_keys.add(key)
                ident_candidates[sym_name].append(
                    (
                        _priority(sym_name),
                        CallerReference(
                            symbol_name=sym_name,
                            file_path=rel_path,
                            line=line_no,
                            snippet=_line_snippet(lines, line_no),
                        ),
                    )
                )

        if is_test and (stem_match or matched_test_symbols):
            reasons: list[str] = []
            if stem_match:
                reasons.append(f"Matches modified file {', '.join(matched_mod_files)}")
            if matched_test_symbols:
                reasons.append(
                    f"References modified symbol(s): {', '.join(sorted(matched_test_symbols))}"
                )
            related_tests.append(
                RelatedTestFile(
                    file_path=rel_path,
                    reason="; ".join(reasons),
                    excerpt=_build_test_excerpt(lines, first_test_hit_line),
                )
            )

    callers: list[CallerReference] = []
    for sym_name in sorted(target_names):
        calls_sorted = sorted(
            call_candidates[sym_name], key=lambda item: (item[0], item[1].file_path, item[1].line)
        )
        idents_sorted = sorted(
            ident_candidates[sym_name], key=lambda item: (item[0], item[1].file_path, item[1].line)
        )
        picked = [item[1] for item in calls_sorted[:MAX_CALLERS_PER_SYMBOL]]
        if len(picked) < MAX_CALLERS_PER_SYMBOL:
            needed = MAX_CALLERS_PER_SYMBOL - len(picked)
            picked.extend(item[1] for item in idents_sorted[:needed])
        callers.extend(picked)

    return callers, related_tests


def _apply_budget(
    symbols: list[ASTSymbolContext],
    callers: list[CallerReference],
    related_tests: list[RelatedTestFile],
    max_chars: int,
) -> ASTContext:
    budget = max(0, max_chars)
    remaining = budget
    truncated = False

    kept_symbols: list[ASTSymbolContext] = []
    for sym in symbols:
        if remaining <= 0:
            truncated = True
            continue
        if len(sym.source) <= remaining:
            kept_symbols.append(sym)
            remaining -= len(sym.source)
        else:
            truncated = True
            kept_symbols.append(sym.model_copy(update={"source": sym.source[:remaining]}))
            remaining = 0

    kept_callers: list[CallerReference] = []
    for caller in callers:
        if len(caller.snippet) <= remaining:
            kept_callers.append(caller)
            remaining -= len(caller.snippet)
        else:
            truncated = True

    kept_tests: list[RelatedTestFile] = []
    for test_file in related_tests:
        if len(test_file.excerpt) <= remaining:
            kept_tests.append(test_file)
            remaining -= len(test_file.excerpt)
        elif remaining > 0:
            truncated = True
            kept_tests.append(test_file.model_copy(update={"excerpt": test_file.excerpt[:remaining]}))
            remaining = 0
        else:
            truncated = True

    total_chars = (
        sum(len(s.source) for s in kept_symbols)
        + sum(len(c.snippet) for c in kept_callers)
        + sum(len(t.excerpt) for t in kept_tests)
    )

    return ASTContext(
        modified_symbols=kept_symbols,
        callers=kept_callers,
        related_tests=kept_tests,
        total_chars=total_chars,
        truncated=truncated,
        error=None,
    )


def extract_ast_context(
    repo_dir: Path,
    diff: str,
    max_chars: int = AST_CONTEXT_CHAR_BUDGET,
) -> ASTContext:
    """Extract modified AST symbols, cross-file callers, and related tests within max_chars."""
    repo_path = Path(repo_dir)
    if not repo_path.exists() or not repo_path.is_dir():
        return ASTContext(error=f"Repository directory does not exist: {repo_path}")

    repo_root = repo_path.resolve()
    modified_lines = _parse_diff_modified_lines(diff)
    if not modified_lines:
        return ASTContext()

    parser = _make_parser()
    symbols = _extract_modified_symbols(repo_root, modified_lines, parser)
    callers, related_tests = _find_callers_and_tests(
        repo_root=repo_root,
        modified_files=set(modified_lines.keys()),
        symbols=symbols,
        parser=parser,
    )
    return _apply_budget(symbols, callers, related_tests, max_chars=max_chars)
