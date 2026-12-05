#!/usr/bin/env bash
set -u
mkdir -p /logs/verifier
cd /app
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -d "${SCRIPT_DIR}/files" ]; then
  cp -r "${SCRIPT_DIR}/files/." /app/
fi

# 1. Existing regression suite (pass_to_pass): any failure yields reward 0.0
P2P_TESTS=("packages/zod/src/v4/classic/tests/anyunknown.test.ts" "packages/zod/src/v4/classic/tests/apply.test.ts" "packages/zod/src/v4/classic/tests/array.test.ts" "packages/zod/src/v4/classic/tests/base.test.ts" "packages/zod/src/v4/classic/tests/default.test.ts" "packages/zod/src/v4/classic/tests/error-utils.test.ts" "packages/zod/src/v4/classic/tests/error.test.ts" "packages/zod/src/v4/classic/tests/firstparty.test.ts" "packages/zod/src/v4/classic/tests/number.test.ts" "packages/zod/src/v4/classic/tests/object.test.ts" "packages/zod/src/v4/classic/tests/pipe.test.ts" "packages/zod/src/v4/classic/tests/registries.test.ts")
if [ "${#P2P_TESTS[@]}" -gt 0 ]; then
  if ! pnpm exec vitest run "${P2P_TESTS[@]}"; then
    echo "Regression (pass_to_pass) suite failed -> reward 0.0"
    echo "0.0" > /logs/verifier/reward.txt
    exit 0
  fi
fi

# 2. Feature tests (fail_to_pass): Vitest runs runtime, AOT compile-mode, and TS typecheck
F2P_TESTS=("packages/zod/src/v4/classic/tests/validate-case-consistency.feature.test.ts")
if [ "${#F2P_TESTS[@]}" -eq 0 ]; then
  echo "0.0" > /logs/verifier/reward.txt
  exit 0
fi

rm -f /tmp/f2p-results.json
pnpm exec vitest run --reporter=json --outputFile=/tmp/f2p-results.json "${F2P_TESTS[@]}"
VITEST_EXIT=$?

node -e '
const fs = require("fs");
let reward = "0.0";
try {
  const data = JSON.parse(fs.readFileSync("/tmp/f2p-results.json", "utf8"));
  const total = Number(data.numTotalTests || 0);
  const passed = Number(data.numPassedTests || 0);
  const failed = Number(data.numFailedTests || 0);
  if (total > 0 && passed === total && failed === 0 && Number(process.argv[1]) === 0) {
    reward = "1.0";
  } else if (total > 0 && passed > 0) {
    reward = (passed / total).toFixed(4);
  }
} catch {
  reward = "0.0";
}
fs.writeFileSync("/logs/verifier/reward.txt", reward + "\n");
console.log("Harbor verifier reward:", reward);
' "$VITEST_EXIT"
