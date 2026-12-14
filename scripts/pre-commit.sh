#!/usr/bin/env bash
# 只检查暂存区涉及的项目，各分支采用相同规则。
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
changed() { ! git diff --cached --quiet -- "$@"; }
if changed backend/app backend/tests; then
    ruff check backend/app backend/tests
    ruff format --check backend/app backend/tests
fi
if changed frontend/src frontend/package.json frontend/package-lock.json; then
    (cd frontend && npm run check)
fi
