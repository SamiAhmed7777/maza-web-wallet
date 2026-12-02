"""Chain-data access for the MAZA ROT, read directly from the lean indexer.

Design note (why there is no second database): the lean indexer already keeps
``addr_tx(address, txid, height, idx, value_sats, direction)`` — a per-address
transaction index — plus ``outputs`` keyed by (txid, vout) and ``txs`` keyed by
txid. That is enough to answer every ROT question with indexed lookups:

  * UTXOs for an address   = outputs of that address's txs that are unspent
  * lastChangeHeight       = MAX(addr_tx.height) for the address
  * history                = IN outputs of the address's txs, OUT outputs of
                             txs that spend the address's outputs

An earlier draft built its own ``output_addr`` table by scanning the whole
indexer database. That meant a multi-gigabyte duplicate store and a permanent
catch-up lag between two databases that could silently disagree. Reading the
indexer directly removes both problems: one source of truth, no derived state
to rebuild, and the ROT starts answering immediately.

The connection is opened READ-ONLY (``mode=ro``). The ROT never writes to the
indexer; the indexer never waits on the ROT (WAL readers do not block writers).
"""

import json
import sqlite3
import threading

MAX_VARIABLES = 500


class StoreError(Exception):
    pass


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


class RotStore(object):
    def __init__(self, indexer_db):
        self.indexer_db = indexer_db
        self._local = threading.local()
        # Fail loudly at startup rather than on the first wallet request.
        probe = self._connect()
        try:
            probe.execute("SELECT 1 FROM blocks LIMIT 1").fetchone()
            probe.execute("SELECT 1 FROM addr_tx LIMIT 1").fetchone()
        finally:
            probe.close()

    def _connect(self):
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % self.indexer_db,
                                   uri=True, timeout=30.0)
        except sqlite3.Error as error:
            raise StoreError("cannot open indexer database: %s" % error)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
        return conn

    def close_thread_connection(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None

    # ------------------------------------------------------------ tip

    def tip(self):
        row = self._conn().execute(
            "SELECT height, hash, time FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
        if row is None:
            return None
        return {"height": int(row["height"]), "hash": row["hash"], "time": int(row["time"])}

    def block_hash(self, height):
        row = self._conn().execute(
            "SELECT hash FROM blocks WHERE height=?", (height,)).fetchone()
        return row["hash"] if row else None

    def checkpoints(self, heights):
        tip = self.tip()
        if tip is None:
            return {}
        wanted = [int(h) for h in heights if 1 <= int(h) <= tip["height"]]
        if tip["height"] not in wanted:
            wanted.append(tip["height"])
        result = {}
        for height in wanted:
            block_hash = self.block_hash(height)
            if block_hash:
                result[height] = block_hash
        return result

    # ------------------------------------------------------------ addresses

    def _address_txids(self, address):
        rows = self._conn().execute(
            "SELECT txid, height FROM addr_tx WHERE address=?", (address,)).fetchall()
        return [(row["txid"], int(row["height"])) for row in rows]

    def last_change_height(self, address):
        row = self._conn().execute(
            "SELECT MAX(height) AS h FROM addr_tx WHERE address=?", (address,)).fetchone()
        if row is None or row["h"] is None:
            return None
        return int(row["h"])

    def _outputs_for(self, txids):
        """Every output of the given txs, with its creating height."""
        rows = []
        for chunk in _chunks(txids, MAX_VARIABLES):
            placeholders = ",".join("?" * len(chunk))
            cursor = self._conn().execute(
                "SELECT o.txid, o.vout, o.addresses_json, o.value_sats, o.script_type,"
                " o.spent_by, t.height"
                " FROM outputs o JOIN txs t ON t.txid=o.txid"
                " WHERE o.txid IN (%s)" % placeholders, list(chunk))
            rows.extend(cursor.fetchall())
        return rows

    @staticmethod
    def _output_addresses(row):
        try:
            addresses = json.loads(row["addresses_json"])
        except (TypeError, ValueError):
            return []
        if not isinstance(addresses, list):
            return []
        return [a for a in addresses if isinstance(a, str)]

    def utxos(self, address, tip_height):
        """Unspent P2PKH outputs for one address, oldest first.

        Measured on the live 13 GB indexer: a single
        ``addr_tx JOIN outputs ON txid`` query made SQLite scan the whole
        outputs table (over 120 s for a 560-tx address), while pulling the
        address's txids from the addr_tx index and looking outputs up by
        txid prefix answered the same question in under 5 s. Keep the
        chunked form; do not "simplify" it back into one join without
        re-measuring on the real database.
        """
        txids = [txid for txid, _height in self._address_txids(address)]
        if not txids:
            return []
        utxos = []
        for row in self._outputs_for(txids):
            if row["spent_by"] is not None:
                continue
            if row["script_type"] != "p2pkh":
                continue
            if address not in self._output_addresses(row):
                continue
            height = int(row["height"])
            if height < 1 or height > tip_height:
                continue
            utxos.append({"txid": row["txid"], "vout": int(row["vout"]),
                          "value": int(row["value_sats"]), "height": height})
        utxos.sort(key=lambda u: (u["height"], u["txid"], u["vout"]))
        return utxos

    def address_state(self, address, tip_height, script):
        utxos = self.utxos(address, tip_height)
        for utxo in utxos:
            utxo["scriptPubKey"] = script
            utxo["confirmations"] = tip_height - utxo["height"] + 1
        return {"address": address, "lastChangeHeight": self.last_change_height(address),
                "balance": sum(u["value"] for u in utxos), "utxos": utxos}

    # ------------------------------------------------------------ history

    def history(self, addresses, tip_height, limit):
        """Confirmed IN events and external OUT events for an address set.

        IN  = an output to one of our addresses in a transaction that spends
              none of our outputs (this is what keeps wallet change out).
        OUT = an output to a non-wallet address in a transaction that spends
              at least one of our outputs.
        """
        ours = set(addresses)
        our_txids = set()
        for address in addresses:
            for txid, _height in self._address_txids(address):
                our_txids.add(txid)
        if not our_txids:
            return []

        rows = self._outputs_for(sorted(our_txids))
        spends = set()
        for row in rows:
            # Only an output that BELONGS to the wallet makes its spender a
            # wallet spend. A wallet transaction also carries outputs to
            # external recipients; when one of those is spent later by its
            # owner, that must never appear as wallet activity.
            if row["spent_by"] and any(a in ours for a in self._output_addresses(row)):
                spends.add(row["spent_by"])
        spending_rows = self._outputs_for(sorted(spends)) if spends else []

        events = []
        seen = set()
        for row in rows:
            if row["script_type"] != "p2pkh":
                continue
            if row["txid"] in spends:
                continue
            for address in self._output_addresses(row):
                if address not in ours:
                    continue
                key = (row["txid"], int(row["vout"]), address)
                if key in seen:
                    continue
                seen.add(key)
                events.append({"direction": "IN", "txid": row["txid"],
                               "vout": int(row["vout"]), "value": int(row["value_sats"]),
                               "address": address, "height": int(row["height"]),
                               "timestamp": self._block_time(int(row["height"]))})
        for row in spending_rows:
            if row["script_type"] != "p2pkh":
                continue
            outputs = self._output_addresses(row)
            if len(outputs) != 1 or outputs[0] in ours:
                continue
            key = (row["txid"], int(row["vout"]), outputs[0])
            if key in seen:
                continue
            seen.add(key)
            events.append({"direction": "OUT", "txid": row["txid"],
                           "vout": int(row["vout"]), "value": int(row["value_sats"]),
                           "address": outputs[0], "height": int(row["height"]),
                           "timestamp": self._block_time(int(row["height"]))})

        events.sort(key=lambda e: (e["height"], e["txid"], e["vout"]))
        events = [e for e in events if 1 <= e["height"] <= tip_height]
        if len(events) > limit:
            events = events[-limit:]
        return events

    def _block_time(self, height):
        cached = getattr(self._local, "times", None)
        if cached is None:
            cached = {}
            self._local.times = cached
        if height in cached:
            return cached[height]
        row = self._conn().execute("SELECT time FROM blocks WHERE height=?", (height,)).fetchone()
        value = int(row["time"]) if row else 1
        cached[height] = value
        return value

    # ------------------------------------------------------------ tx

    def tx_outputs(self, txid):
        """Outputs of one confirmed transaction: [(vout, addresses, value_sats)]."""
        rows = self._conn().execute(
            "SELECT vout, addresses_json, value_sats FROM outputs WHERE txid=?"
            " ORDER BY vout", (txid,)).fetchall()
        return [(int(row["vout"]), self._output_addresses(row), int(row["value_sats"]))
                for row in rows]

    def transaction(self, txid):
        row = self._conn().execute(
            "SELECT t.txid, t.height, t.hex, b.time, b.hash FROM txs t"
            " JOIN blocks b ON b.height=t.height WHERE t.txid=?", (txid,)).fetchone()
        if row is None:
            return None
        return {"txid": row["txid"], "height": int(row["height"]), "hex": row["hex"],
                "time": int(row["time"]), "blockhash": row["hash"]}
