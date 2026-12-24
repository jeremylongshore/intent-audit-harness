#!/usr/bin/env bash
# Aggregate deterministic/offline test entry point for contributors and releases.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SUITES=(
  tests/regression/run-regression.sh
  tests/escape-scan/run-escape-scan-tests.sh
  tests/worktree-run/run-worktree-run-tests.sh
  tests/harness-hash/run-harness-hash-tests.sh
  tests/semver/run-semver-tests.sh
  tests/cred-gate/run-cred-gate-tests.sh
  tests/classify/run-classify-tests.sh
  tests/conform/run-conform-tests.sh
  tests/install/run-install-tests.sh
  tests/audit/run-audit-tests.sh
  tests/scan/run-scan-tests.sh
  tests/currency/run-currency-tests.sh
  tests/migration-notes/run-migration-notes-tests.sh
  tests/crap-score/run-crap-score-tests.sh
  tests/golden/run-golden.sh
  tests/dns-preflight/run-dns-preflight-tests.sh
  tests/kernel-shadow/run-kernel-shadow-tests.sh
)

cd "$ROOT"
for suite in "${SUITES[@]}"; do
  echo "==> $suite"
  if [[ "$suite" == tests/crap-score/run-crap-score-tests.sh && -n "${AUDIT_HARNESS_MEASUREMENT_TYPESCRIPT_ROOT:-}" ]]; then
    AUDIT_HARNESS_TYPESCRIPT_ROOT="$AUDIT_HARNESS_MEASUREMENT_TYPESCRIPT_ROOT" bash "$suite"
  else
    bash "$suite"
  fi
done

node --test tests/cli/timeout.test.cjs

python3 tests/skill-gates/test_skill_gates.py
python3 tests/signing-pins/test_signing_pins.py
python3 tests/emit-evidence/test_jrig_profile.py
python3 tests/supply-chain/test_policy.py
python3 tests/verify-jrig/test_resolver.py
python3 tests/shipped/test_gates_and_wrappers.py
python3 tests/measurement/test_measurement_baseline.py
python3 tests/measurement/test_measurement_runner.py
python3 tests/measurement/test_node_measurement.py
python3 -m unittest discover -s tests/release-assets -p 'test_*.py'

echo "All deterministic core suites passed."
