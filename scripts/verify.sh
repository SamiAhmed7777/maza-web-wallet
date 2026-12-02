#!/usr/bin/env bash
# One command to verify this tree. Prints PASS/FAIL/SKIP per stage and exits
# non-zero on any FAIL. Stages that need the upstream CC-WALLET tree skip
# cleanly when it is absent (run scripts/setup.sh first to fetch it).
#
# Stage logs go to a private temporary directory. The mutation stage mutates a
# COPY of the package, never this tree. The integration stage does write the
# proxy's own state under ./CC-PROXY (gitignored) because proxy.php derives that
# path from its own location, so that stage needs a writable checkout.
set -uo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
cd "$here"
work="$(mktemp -d "${TMPDIR:-/tmp}/maza-verify.XXXXXX")"
trap 'rm -rf "$work"' EXIT

fail=0
skip=0

stage() { printf '\n== %s ==\n' "$1"; }
ok()    { echo "PASS  $1"; }
bad()   { echo "FAIL  $1"; fail=1; }
skipped() { echo "SKIP  $1"; skip=$((skip+1)); }

stage "ROT unit suite"
if python3 -m unittest discover -s tests -p "test_maza_rot*.py" > "$work/unit.log" 2>&1; then
  ok "$(grep -o 'Ran [0-9]* tests' "$work/unit.log" | tail -1)"
else
  bad "unit suite"; tail -20 "$work/unit.log"
fi

stage "mutation check (do the regression tests actually guard the fixes)"
if python3 scripts/mutation_check.py > "$work/mutants.log" 2>&1; then
  ok "$(grep -c '^CAUGHT' "$work/mutants.log") mutants caught"
else
  bad "mutation check"; tail -20 "$work/mutants.log"
fi

stage "independent derivation oracle"
if python3 tools/maza_oracle.py > "$work/oracle.log" 2>&1; then
  ok "vectors agree"
else
  bad "oracle"; tail -20 "$work/oracle.log"
fi

if [ -f cc/rooty.js ]; then
  stage "wallet coin specification"
  if node tests/test_maza_coin_spec.js > "$work/spec.log" 2>&1; then
    ok "coin spec contract"
  else
    bad "coin spec"; tail -20 "$work/spec.log"
  fi
  stage "php syntax"
  if php -l cc/proxy.php > "$work/php.log" 2>&1; then
    ok "proxy.php"
  else
    bad "proxy.php"; cat "$work/php.log"
  fi
  stage "proxy <-> ROT integration (incl. protocol-1 registration)"
  if python3 tools/integration_harness.py > "$work/int.log" 2>&1; then
    ok "$(grep -c '^PASS' "$work/int.log") checks"
  else
    bad "integration"; tail -30 "$work/int.log"
  fi
  stage "browser end-to-end"
  if python3 tools/ui_e2e.py > "$work/e2e.log" 2>&1; then
    ok "$(tail -1 "$work/e2e.log")"
  else
    bad "browser e2e"; tail -20 "$work/e2e.log"
  fi
else
  skipped "wallet-side stages (cc/ missing — run scripts/setup.sh)"
fi

printf '\n'
if [ "$fail" -ne 0 ]; then
  echo "RESULT: FAIL"
  exit 1
fi
if [ "$skip" -ne 0 ]; then
  echo "RESULT: PARTIAL — ${skip} stage(s) skipped, so the wallet-side"
  echo "        deliverable is NOT covered by this run (run scripts/setup.sh)."
  exit 2
fi
echo "RESULT: PASS — every stage ran and passed"
