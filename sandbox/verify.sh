#!/usr/bin/env bash
set -u

REPO_DIR="${REPO_DIR:-/repo}"
PATCH_FILE="${PATCH_FILE:-/patch/fix.patch}"
RELATED_TESTS_FILE="${RELATED_TESTS_FILE:-/patch/related_tests.txt}"
WORK_DIR="${WORK_DIR:-/work}"

if [ ! -d "$REPO_DIR" ]; then
    echo "ERROR: repo directory not found: $REPO_DIR" >&2
    echo "===STEP:git_apply:START==="
    echo "Repository directory missing: $REPO_DIR"
    echo "===STEP:git_apply:EXIT=1==="
    echo "===STEP:ruff:EXIT=SKIPPED==="
    echo "===STEP:pytest:EXIT=SKIPPED==="
    exit 1
fi

if [ ! -s "$PATCH_FILE" ]; then
    echo "ERROR: patch file missing or empty: $PATCH_FILE" >&2
    echo "===STEP:git_apply:START==="
    echo "Patch file missing or empty: $PATCH_FILE"
    echo "===STEP:git_apply:EXIT=1==="
    echo "===STEP:ruff:EXIT=SKIPPED==="
    echo "===STEP:pytest:EXIT=SKIPPED==="
    exit 1
fi

cp -r "$REPO_DIR/." "$WORK_DIR/"
chmod -R u+w "$WORK_DIR" 2>/dev/null || true
cd "$WORK_DIR" || exit 1

echo "===STEP:git_apply:START==="
git apply --check "$PATCH_FILE" 2>&1
CHECK_RC=$?
if [ "$CHECK_RC" -ne 0 ]; then
    echo "===STEP:git_apply:EXIT=${CHECK_RC}==="
    echo "===STEP:ruff:EXIT=SKIPPED==="
    echo "===STEP:pytest:EXIT=SKIPPED==="
    exit "$CHECK_RC"
fi

git apply "$PATCH_FILE" 2>&1
APPLY_RC=$?
echo "===STEP:git_apply:EXIT=${APPLY_RC}==="
if [ "$APPLY_RC" -ne 0 ]; then
    echo "===STEP:ruff:EXIT=SKIPPED==="
    echo "===STEP:pytest:EXIT=SKIPPED==="
    exit "$APPLY_RC"
fi

mapfile -t MODIFIED_PY < <(git apply --numstat "$PATCH_FILE" 2>/dev/null | cut -f3 | grep '\.py$' || true)
EXISTING_PY=()
for f in "${MODIFIED_PY[@]}"; do
    if [ -f "$f" ]; then
        EXISTING_PY+=("$f")
    fi
done

echo "===STEP:ruff:START==="
if [ "${#EXISTING_PY[@]}" -eq 0 ]; then
    echo "No modified Python files to check with ruff."
    echo "===STEP:ruff:EXIT=SKIPPED==="
else
    ruff check --select E9,F63,F7,F82 -- "${EXISTING_PY[@]}" 2>&1
    RUFF_RC=$?
    echo "===STEP:ruff:EXIT=${RUFF_RC}==="
    if [ "$RUFF_RC" -ne 0 ]; then
        echo "===STEP:pytest:EXIT=SKIPPED==="
        exit "$RUFF_RC"
    fi
fi

TEST_TARGETS=()
if [ "$#" -gt 0 ]; then
    for t in "$@"; do
        if [ -e "$t" ]; then
            TEST_TARGETS+=("$t")
        fi
    done
elif [ -s "$RELATED_TESTS_FILE" ]; then
    while IFS= read -r t || [ -n "$t" ]; do
        if [ -n "$t" ] && [ -e "$t" ]; then
            TEST_TARGETS+=("$t")
        fi
    done < "$RELATED_TESTS_FILE"
fi

echo "===STEP:pytest:START==="
if [ "${#TEST_TARGETS[@]}" -gt 0 ]; then
    python -m pytest -q --maxfail=3 -- "${TEST_TARGETS[@]}" 2>&1
else
    python -m pytest -q --maxfail=3 2>&1
fi
PYTEST_RC=$?
echo "===STEP:pytest:EXIT=${PYTEST_RC}==="

exit "$PYTEST_RC"
