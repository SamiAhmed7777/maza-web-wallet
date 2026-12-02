# maza-web-wallet — MAZA's side of CC-WALLET

Mazacoin joining the CommunityCoins wallet network. Two deliverables:

1. **`maza_rot/`** — the MAZA ROT (RingOfTrust) service: the per-coin observer
   layer CC-WALLET's proxy talks to. Speaks the exact contract the proxy's own
   validators enforce: `status`, `pubs` (full and delta), `history`, `send`,
   `txstatus`, `zeroconf`, with optional CCP1 HMAC framing plus protocol-1
   registration and heartbeat.
2. **`patches/0001-cc-wallet-maza-coin.patch`** — the upstream contribution:
   MAZA as an operational wallet coin (`cc/rooty.js`), a MAZA protocol entry in
   `cc/proxy.php`, and the asset version bump. 46 added lines across 3 files.

**`cc/` is NOT in this repository.** Upstream CC-WALLET carries no license, so
their tree is never vendored here; `scripts/setup.sh` fetches the exact commit
this patch was verified against and applies the patch. The wallet-side commands
below need that step first — without it they are skipped, not silently passed.

## Quick start

```sh
# 1. fetch upstream CC-WALLET at the pinned commit + apply the MAZA patch
bash scripts/setup.sh

# 2. everything at once (unit, mutation, oracle, coin spec, php, integration, browser)
bash scripts/verify.sh

# ...or one stage at a time
python3 -m unittest discover -s tests -p "test_maza_rot*.py"   # ROT unit suite
python3 scripts/mutation_check.py                              # do the tests guard the fixes?
python3 tools/maza_oracle.py                                   # independent vectors
node tests/test_maza_coin_spec.js                              # coin spec contract
python3 tools/integration_harness.py                           # real proxy.php <-> ROT
python3 tools/ui_e2e.py                                        # real wallet page in Chromium
```

`scripts/verify.sh` reports one of three results and never blurs them:

* `RESULT: PASS` — every stage ran and passed;
* `RESULT: PARTIAL` (exit 2) — some stages were skipped (e.g. `cc/` absent), so
  the run does **not** cover the wallet-side deliverable;
* `RESULT: FAIL` (exit 1) — a stage ran and failed.

Run the ROT itself:

```sh
MAZA_ROT_INDEXER_DB=/var/lib/maza-indexer/maza_indexer.db \
MAZA_ROT_NODE_CONF=/etc/maza/maza.conf \
python3 -m maza_rot serve
```

Deployment (accounts, unit file, proxy wiring, verification):
`deploy/maza/README.md`.

## Where the chain data comes from

The ROT reads the existing MAZA lean indexer database **read-only** and uses the
node's RPC only for broadcast, mempool and height. It keeps no derived index and
holds no keys — it never signs and never constructs a payment.

## Documents

* `docs/MAZA-INTEGRATION.md` — what changed, why, measured behaviour, evidence,
  and the open items before this can be called "supported".
* `docs/mutation-evidence.txt` — the mutation run behind the regression claims.
* `PLAN.md` — the original survey of CC-WALLET (architecture, licensing,
  options) written before any code.
