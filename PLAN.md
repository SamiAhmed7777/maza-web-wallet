# MAZA browser wallet — survey and plan

Status: **decision pending with Sami** (asked 2026-12-01). Nothing has been
changed on any server, repo or cron. This file is the read-only survey result.

Source studied: `github.com/communitycoins/CC-WALLET` (canonical upstream
`git.communitycoins.org/Communitycoins.Rooty/CC-WALLET`), cloned to
`/root/.hermes/cache/scratch/cc-wallet-probe` at commit `9e1709b` ("cache-busting",
2026-10-29).

## 1. Licensing finding — blocks a direct port

- No `LICENSE` file in the tree; no copyright notice in README, `index.html`
  or `rooty.js`; `api.github.com/repos/communitycoins/CC-WALLET` returns
  `"license": null`; the repo has no tags and one commit.
- Default copyright applies: **all rights reserved**. Copying their code into a
  MAZA product is not permitted without the authors' grant.
- Facts about their architecture and wire interfaces are not copyrightable, and
  the plan below is written from the interfaces, not from their implementation.

## 2. MAZA parameters — verified from two independent sources

| Parameter | MAZA (mainnet) | Source A | Source B |
|---|---|---|---|
| PUBKEY_ADDRESS (P2PKH version) | 50 (`0x32`) | `maza-mobile-wallet/DECISIONS.md` D18 table (fetched from MazaCore v0.16.3 `chainparams.cpp:171-173`) | CC-WALLET bundle `js/bitcoinjs-lib-3.3.2-POS-DEM.js` `maza` network entry |
| SCRIPT_ADDRESS | 9 (`0x09`) | same | same |
| WIF | 224 (`0xe0`) | same | same |
| BIP44 coin type | 13 → `m/44'/13'/0'/0/i` | DECISIONS.md D5/D18 | bundle `HD: 13` |
| Decimals | 8 | DECISIONS.md | CC-WALLET `unitsPerCoin: 100000000` pattern for 8-decimal coins |
| Payment URI scheme | `maza:` | DECISIONS.md (MazaCore `guiutil.cpp:213-215`) | — |
| Address type | legacy P2PKH only | mobile wallet is legacy-only | CC-WALLET ROT indexes P2PKH only |

Note: the bundle carries a `maza` entry but the upstream wallet exposes no MAZA
`stateService`, is not in `walletCoinTargets`, and has no MAZA ROT — i.e. MAZA is
a calculator-only placeholder there, not a supported coin.

## 3. What CC-WALLET's three layers require (interface facts)

Front-end (browser, keys local) → proxy (PHP, one HTTPS endpoint) → ROT
(per-coin indexer beside a coin Core).

Wire contract a MAZA backend must satisfy, as enforced by `proxy.php`'s own
validators:

- Transport: one request line per TCP connection, `\n`-terminated.
  Protocol 0 (legacy, plain): `<id>|pubs|<addr,...>` or
  `<id>|pubs|<height>;<addr,...>;<lastChangeHeights>`; `<id>|history|<addr,...>`;
  `<id>|send|<rawtx hex>`; `<id>|txstatus|<txid>`;
  `<id>|zeroconf|<txid>,<address>,<amountSats>`.
  Protocol 1 wraps the same body in `CCP1|proxyId|rotId|ts|hmac-sha256|body`.
- `pubs` response (JSON): `{ok,id,coin,height,blockHash,mode?,
  addresses:[{address,lastChangeHeight,balance,utxos:[{txid,vout,value,height,scriptPubKey}]}]}`;
  confirmations are derived by the client as `height - utxo.height + 1`;
  address balance must equal the UTXO sum; heights must not regress; a delta
  mode address may not repeat an unchanged `lastChangeHeight`.
- `history` response: `{ok,id,coin,height,blockHash,events:[{direction:"IN"|"OUT",
  txid,vout,value,address,height,time}]}` — incoming outputs plus external
  outgoing payments only; wallet change excluded.
- `send`: `{id,coin,technical,status:"ACCEPTED"|"KNOWN"|"REJECTED",txid,...}`;
  the proxy recomputes the txid from the raw hex and rejects a mismatch before
  forwarding, so the ROT must not trust the client's txid.
- `txstatus`: `{status:"MEMPOOL"|"CONFIRMED"|"UNKNOWN"|"REJECTED",...}`.
- `zeroconf`: `{status:"SEEN"|"NOT_SEEN"|"OUTPUT_MISMATCH"|"CONFIRMED"|"REJECTED",
  address,amountSats}` — echo the queried address and amount.
- Proxy-side per-coin config: `p2pkhVersion`, optional `bech32Hrp`, a
  `anchorHeight`/`anchorHash` checkpoint pair, and a pinned ROT endpoint list.

## 4. What we already have for MAZA

- `mazad` node on samihost (RPC `127.0.0.1:12832`, no txindex needed for our path).
- `maza_indexer` — stdlib Python, sqlite WAL, full-chain ingest from
  `getblock <hash> 2`, reorg-safe, JSON API (`/health`, `/api/v0/address|tx|block|proof|search|stats`).
- Schema already holds what a ROT needs: `blocks(height,hash,header_hex,merkleroot,ntx,time)`,
  `txs(txid,height,idx,hex)`, `outputs(txid,vout,addresses_json,value_sats,script_type,spent_by,spent_height)`,
  `addr_tx(address,txid,height,idx,value_sats,direction)`.
- Broadcast path + `tools/txverify.py` offline transaction verifier.
- Deterministic BIP39/BIP32 test vectors already pinned in the mobile wallet suite.

### The one real gap

`outputs` has no address index (`addresses_json` is text), so "UTXOs for these
51 addresses" would be a table scan per request. Fix: add an additive
`output_addr(address,txid,vout)` index table written at ingest, plus a one-pass
backfill from the existing `outputs` rows (no chain resync). This is a schema
addition to a live service — it needs the normal judge-gated deploy.

## 5. Two build options

### Option A (recommended): our own MAZA browser wallet

Same architecture, our code. Single-coin, no multicoin calculator, no 11
languages — a focused MAZA wallet:

1. **Core (pure JS, no DOM):** BIP39/BIP32 derivation at `m/44'/13'`, P2PKH
   encode/decode, tx build/sign (low-S, SIGHASH_ALL), fee policy, amount/URI
   parsing. Known-answer vectors fetched, never recalled.
2. **State client:** talks to our indexer through a thin proxy; atomic snapshot
   (height + blockHash + per-address UTXOs), delta refresh, confirmations
   computed locally, stale/malformed state fails closed for Send.
3. **UI:** BALANCE / RECEIVE / SEND / HISTORY, QR both ways, PIN + encrypted
   seed at rest (reuse the SeedVault/SeedCryptAes design), address book.
4. **Backend:** a MAZA "ROT-equivalent" service (stdlib Python) on top of the
   indexer DB + node RPC — state, history, send, txstatus, zeroconf — so the
   same service can also be contributed upstream to CommunityCoins later.
5. **Tests:** offline suite (derivation, signing, state parsing, fee, reorg
   handling), `txverify.py` on every signed tx, one live state read, then one
   real send/receive on mainnet with a small amount.

Size: a few days of build runs, staged so each stage is testable on its own.

### Option B: license + port CC-WALLET

Ask CommunityCoins for a written grant (MIT/Apache/GPL or explicit permission).
If granted: add `MAZA` to their coin protocol table + `stateService`, write the
MAZA ROT, run their acceptance gate. Faster to a familiar UI, but the product
then ships someone else's codebase and depends on their terms and their pace.

Either option can additionally offer MAZA support upstream (coin spec + indexer
adapter) — their README invites coins one at a time.

## 6. Hosting

- Development/testing: samihost subdomain in front of the node + indexer.
- Public launch: Maza-owned hosting, per the standing end-state rule (Maza runs
  on its own servers; no personal-machine endpoints or credentials in shipped paths).
  The build keeps the endpoint and any token in configuration, not in code.

## 7. Acceptance gate for either option

- Deterministic recovery: the pinned test mnemonic reproduces the pinned
  addresses at indices 0, 1, 10 and the passphrase address.
- Signed-transaction vectors byte-identical to the pinned ones; `txverify.py`
  passes on every produced tx.
- State: atomic snapshot, delta merge, height-regression refusal, duplicate
  outpoint refusal, balance == UTXO sum.
- Live: one real send and one receive, confirmed, with history and status
  agreeing with the node.
- Judge grade ≥ B before any deploy; deploy verified by read-back.
