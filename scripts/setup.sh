#!/usr/bin/env bash
# Recreate the working tree the tests expect: upstream CC-WALLET at the exact
# commit the patch was verified against, plus the MAZA patch.
#
# The upstream tree is deliberately NOT vendored into this repository — it has
# no license, so we keep our own code here and re-create theirs from source on
# demand. Pinning the commit keeps patch applicability and the wallet-side test
# results reproducible.
set -euo pipefail

UPSTREAM="https://github.com/communitycoins/CC-WALLET"
PINNED_COMMIT="9e1709b4daf947d4621d4ac07a6df2b93f4e482e"   # verified 2026-12-01

here="$(cd "$(dirname "$0")/.." && pwd)"
cd "$here"

if [ ! -d cc ]; then
  mkdir cc
  git -C cc init -q
  git -C cc remote add origin "$UPSTREAM"
  git -C cc fetch -q --depth 1 origin "$PINNED_COMMIT"
  git -C cc checkout -q FETCH_HEAD
fi

head="$(git -C cc rev-parse HEAD)"
if [ "$head" != "$PINNED_COMMIT" ]; then
  echo "cc/ is at $head, expected $PINNED_COMMIT" >&2
  echo "remove cc/ and re-run this script to reset it" >&2
  exit 1
fi

if git -C cc apply --check ../patches/0001-cc-wallet-maza-coin.patch 2>/dev/null; then
  git -C cc apply ../patches/0001-cc-wallet-maza-coin.patch
  echo "applied patches/0001-cc-wallet-maza-coin.patch"
elif git -C cc apply --check --reverse ../patches/0001-cc-wallet-maza-coin.patch 2>/dev/null; then
  echo "patch already applied"
else
  echo "patch does not apply to $PINNED_COMMIT — regenerate it" >&2
  exit 1
fi

echo "cc/ ready at $(git -C cc rev-parse --short HEAD)"
