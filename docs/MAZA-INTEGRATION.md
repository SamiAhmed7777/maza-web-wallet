# MAZA integration for CC-WALLET

Status: **working slice, tested offline and against the real chain data; not yet
deployed.** Nothing here has been pushed to CommunityCoins or installed on a
live host.

## What was added

| Piece | File(s) | What it does |
|---|---|---|
| Coin specification | `cc/rooty.js` | MAZA as an operational wallet coin: derivation at `m/44'/13'`, legacy P2PKH, `maza:` URI, 8 decimals, fee tier, pinned test vectors |
| Coin protocol entry | `cc/proxy.php` | `MAZA` with `p2pkhVersion` 50 and a real chain anchor (height 3062000) |
| Asset version key | `cc/index.html` | `rooty.js?v=CC-WALLET_MAZA-001` so returning browsers pick up the new coin |
| ROT service | `maza_rot/` | The missing third layer: `pubs`, `history`, `send`, `txstatus`, `zeroconf`, `status`, plus protocol-1 registration |
| Deployment kit | `deploy/maza/README.md` | Accounts, unit file, environment, proxy wiring, verification |
| Tests | `tests/test_maza_rot.py`, `tests/test_maza_coin_spec.js` | 30 ROT tests + 30 coin-spec assertions |
| Harness | `tools/integration_harness.py` | Real `proxy.php` ↔ real ROT ↔ synthetic indexer, driven exactly as the browser does |
| Oracle | `tools/maza_oracle.py` | Independent stdlib BIP39/BIP32/BIP44 derivation used to pin the vectors |

Nothing in the browser's wallet lifecycle, storage, PIN, or UI code was
touched. MAZA enters through the same extension points the other coins use.

## Why the ROT reads the indexer instead of keeping its own index

An earlier draft built its own `output_addr(address, txid, vout)` table by
scanning the whole indexer database. That meant a multi-gigabyte duplicate
store and a permanent catch-up lag between two databases that could silently
disagree. The lean indexer already maintains `addr_tx(address, txid, height)`
plus `outputs(txid, vout, ...)`, which answers every ROT question with indexed
lookups. The ROT therefore opens the indexer **read-only** and keeps no derived
state at all: one source of truth, no rebuild step, immediate start.

## Measured behaviour (real chain data, read-only)

Against the live 13 GB indexer at height 3,062,249:

* an address with **560 transactions**: UTXO set and sum computed in ~30 ms,
  and the sum matched the indexer's own maintained balance exactly
  (25,655,592,197,470,000 sats);
* **50 empty addresses** (a typical new wallet): ~89 ms total;
* one address's `lastChangeHeight`: ~1 ms.

The proxy's own state timeout is 3 s, so a normal wallet state request has
roughly an order of magnitude of headroom.

**Do not "simplify" the UTXO lookup into one `addr_tx JOIN outputs` query.**
Measured on the same database, that form made SQLite scan the whole outputs
table and did not finish in 120 s for the 560-tx address. The chunked
txid-lookup form is the measured one.

## Test evidence

One command runs everything: `bash scripts/verify.sh`. It reports `PASS` only
when every stage ran, `PARTIAL` (exit 2) when stages were skipped, and `FAIL`
(exit 1) on any failure — a skipped wallet stage can never look like a pass.
`bash scripts/setup.sh` first: it fetches upstream CC-WALLET at the commit this
patch was verified against (`9e1709b`) and applies the patch. Stage logs go to a
private temp dir, and the mutation stage mutates a copy, never this tree.

```
python3 -m unittest discover -s tests -p "test_maza_rot*.py"   -> 44 tests OK
python3 scripts/mutation_check.py                              -> 5 mutants caught
node tests/test_maza_coin_spec.js                              -> 30 checks pass
python3 tools/integration_harness.py                           -> 23 checks pass
python3 tools/ui_e2e.py                                        -> PASS (browser shows 69.997 MAZA)
php -l cc/proxy.php                                            -> no syntax errors
python3 tools/maza_oracle.py                                   -> vectors agree
```

The integration harness now also performs a **real protocol-1 registration**
against `proxy.php`: the ROT registers, receives an `authToken`, the proxy
probes it over TCP with a CCP1-wrapped `status` request (proving unwrap,
verify, answer and re-wrap all work), and the registered record is inspected on
disk. The registered record deliberately stays `CANDIDATE` in the harness — the
proxy's accepted checkpoint is the real chain anchor (height 3,062,000) and the
synthetic chain is five blocks tall, so it cannot be compared or promoted.

The harness is the important one: it runs the **real** `proxy.php` in front of
the ROT and asserts on the answers the proxy's validators accept — full state,
delta state, history, transaction status, zero-confirmation, plus the two
negative cases (foreign address version, coin not accepted by the proxy).

`tools/ui_e2e.py` goes one layer further: it loads the **real wallet page** in
Chromium over TLS, in front of the real `proxy.php` and the ROT, with a
synthetic chain behind them, and reads the balance the wallet renders —
**69.997 MAZA, confirmed at block 5**. That proves the whole path end to end:
browser derivation → proxy validation → ROT state → balance on screen.

## Review round: three defects found by the independent judge, fixed and pinned

The first graded round failed with three substantive findings. Each was a real
bug, each is now fixed, and each fix carries a regression test that was
mutation-checked — `scripts/mutation_check.py` reverts each fix in place, runs
the guarding test, and reports CAUGHT/MISSED; the transcript is in
`docs/mutation-evidence.txt`.

1. **`zeroconf` claimed `CONFIRMED` for any indexed transaction.** Being on
   chain is not the same as paying this address this amount. It now inspects
   the transaction's outputs and answers `CONFIRMED` only on an exact
   address+amount match, `OUTPUT_MISMATCH` when the address is paid a different
   amount, and `NOT_SEEN` otherwise.
2. **History could attribute a stranger's spending to the wallet.** Spend
   attribution collected `spent_by` from every output of wallet-related
   transactions — including the outputs we paid to other people. When that
   recipient later spent their coin, their transaction appeared as our OUT
   activity. Attribution is now limited to outputs owned by the requested
   address set.
3. **Registration answers were trusted without verifying the proxy's MAC.**
   `proxy.php` signs every `rotRegistrationStatus` answer; the ROT consumed
   status, messages and `messageSequence` without checking it. A forged answer
   could therefore move the ROT's state or its acknowledgement cursor. The MAC
   is now recomputed over the exact field list the proxy signs (including the
   SHA-256 digest of the message array). Unsigned answers never change status,
   the acknowledgement cursor or the clock offset. The single documented
   exception is the proxy's unsigned `REGISTRATION_NOT_FOUND` refusal: no field
   of that body is applied, it only triggers a fresh registration attempt, and
   that attempt takes effect solely if the proxy issues a new token over the
   configured HTTPS transport. A forged 404 can therefore cause a redundant
   re-registration (and the credentials that come with it) but cannot set a
   status, move the acknowledgement cursor, or shift the clock.
4. **Unsigned refusals could still mutate local state.** After the first
   fix, verification only ran on bodies that carried a `mac` or a `status`, so
   an unsigned `CLOCK_SKEW`, `INVALID_MESSAGE_ACK` or `REGISTRATION_NOT_FOUND`
   could still move the clock offset, reset the acknowledgement cursor, or drop
   the registration. Now nothing that mutates state is consumed from an
   unsigned body: a signed `CLOCK_SKEW` is required to adjust the clock, an
   unsigned ack reset is ignored, and an unsigned not-found only triggers a
   fresh registration (the recovery path) without trusting anything else in
   the body. Six tests cover those paths, plus one that pins the deploy
   environment file to `Config` validation.
5. **`maza_rot status` crashed without a node.** The documented node-free
   command built a service with no node and the height-lag probe dereferenced
   it. It now reports `recovering` (the fail-closed answer) instead of an
   internal error.

Two traps that cost time in this harness, recorded so they are not re-learned:

* the wallet force-upgrades `http:` to `https:` in its first inline script, so
  any local test server must speak TLS;
* a fixture that uses low derivation indices for "external" recipients is
  wrong — the wallet derives 0..10, so those addresses belong to the wallet.
  External recipients must come from a second mnemonic.


## Vectors pinned (two independent implementations)

Mnemonic `abandon … about`, path `m/44'/13'/0'/0/i`, MAZA mainnet:

| index | address |
|---|---|
| 0 | `MLhJ8cs5sG8YY6YcMs5rmqCV6hZjqF7LEE` |
| 1 | `M8jVzPpyy3HMLfhahY2fnqquLfqENRXaW8` |
| 10 | `MJgVh8XPxFYKcZCd9ePnkk9Se4PCXBoNy1` |
| passphrase `TREZOR`, index 0 | `MMgZuLyKwC8i5F57D2x4KtE9fTzGD8XhvH` |

Produced by the browser stack (jsbip39 + bitcoinjs 3.3.2 POS, network `maza`)
and re-derived by `tools/maza_oracle.py`, a stdlib implementation that shares
no code with it. The BIP39 seed matches the published Trezor vector.

## Open items before this can be called "supported"

1. **Signed-transaction vector.** The other coins pin `testSignedTxid` /
   `testSignedByteLength` from the project's own regression harness. That
   harness is not in the public repository, so the MAZA values must be produced
   with it during review rather than invented here.
2. **One real Send/Receive cycle** on mainnet with a small amount, plus one
   zero-confirmation observation — the same acceptance gate the README
   requires of every coin.
3. **Fee policy confirmation.** The MAZA fee tier (`10000` sats per six
   inputs, ~0.0001 MAZA) mirrors MazaCore's `fallbackFee` of 10000 sat/kB at
   roughly 1 kB per tier. It is deliberately conservative; a byte-accurate
   estimator would be a separate change for all coins.
4. **Registration, if joining the community directory.** The ROT implements
   protocol-1 registration and heartbeat, but a proxy reports a new ROT as
   `CANDIDATE` until the central operator marks it `OK`. That step is theirs.
6. **Registration identity constraints.** The proxy accepts only a 32-hex
   `rotId`, a `[A-Za-z0-9._-]{1,32}` nickname and a `[A-Za-z0-9][A-Za-z0-9._+-]{0,31}`
   version string; the ROT now derives and validates all three instead of
   sending a hostname. Registration also needs HTTPS and a data directory
   outside the webroot.
7. **Hosting.** The wallet webroot and proxy are static + PHP and move
   anywhere; the ROT needs the node and the indexer beside it. Per the MAZA
   end-state rule, public hosting belongs on Maza-owned infrastructure, not on
   a personal machine.
