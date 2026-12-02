"""MAZA ROT — the per-coin observer service CC-WALLET talks to.

ROT ("RingOfTrust") is the third layer of the CC-WALLET architecture: a
service that sits beside a coin Core, keeps a compact index of legacy P2PKH
activity, and answers four questions for a wallet:

  * ``pubs``      — the atomic UTXO/balance state of an address set
  * ``history``   — confirmed incoming outputs and external outgoing payments
  * ``send``      — broadcast an already-signed transaction
  * ``txstatus``  — confirmed / mempool / unknown for one txid
  * ``zeroconf``  — whether a specific txid pays a specific address an amount

This package is the MAZA implementation. It reads its chain data from the
MAZA lean indexer (``maza_indexer``) database and uses the MAZA node's RPC for
broadcast, mempool and timestamps. It never holds a key and never signs.
"""

__version__ = "0.1.0"
