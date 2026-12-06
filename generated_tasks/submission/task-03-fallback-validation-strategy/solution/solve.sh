#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd /app
git apply --check "${SCRIPT_DIR}/fix.patch"
git apply "${SCRIPT_DIR}/fix.patch"
pnpm build
