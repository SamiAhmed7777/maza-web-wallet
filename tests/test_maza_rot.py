"""Offline tests for the MAZA ROT.

Every test runs against a synthetic indexer database built with the REAL
maza_indexer schema (blocks/txs/outputs/addr_tx), so a query that would break
on the live database breaks here first. No network, no node, no chain.
"""

import hashlib
import hmac
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from maza_rot import base58, protocol                     # noqa: E402
from maza_rot.registration import Registration             # noqa: E402
from maza_rot.service import Service, RotServer, txid_of  # noqa: E402
from maza_rot.store import RotStore                        # noqa: E402

MNEMONIC = ("abandon abandon abandon abandon abandon abandon abandon abandon "
            "abandon abandon abandon about")
A = "MLhJ8cs5sG8YY6YcMs5rmqCV6hZjqF7LEE"   # m/44'/13'/0'/0/0
B = "M8jVzPpyy3HMLfhahY2fnqquLfqENRXaW8"   # index 1
C = "MJgVh8XPxFYKcZCd9ePnkk9Se4PCXBoNy1"   # index 10
X = "MNoBSoq2mUcKEm1NgMiWzdL1Ys66xwxtdS"   # second mnemonic, index 0 — external
Y = "MKGYhiQ5LbDBmU5kuEwViDvZxXh3RMkEzU"   # second mnemonic, index 1 — external

INDEXER_SCHEMA = """
CREATE TABLE addresses(address TEXT PRIMARY KEY, balance_sats INTEGER NOT NULL,
                       tx_count INTEGER NOT NULL);
CREATE TABLE blocks(height INTEGER PRIMARY KEY, hash TEXT NOT NULL,
                    header_hex TEXT NOT NULL, merkleroot TEXT NOT NULL,
                    ntx INTEGER NOT NULL, time INTEGER NOT NULL, difficulty REAL NOT NULL);
CREATE TABLE txs(txid TEXT PRIMARY KEY, height INTEGER NOT NULL, idx INTEGER NOT NULL,
                 hex TEXT NOT NULL);
CREATE INDEX txs_height ON txs(height);
CREATE TABLE outputs(txid TEXT NOT NULL, vout INTEGER NOT NULL, addresses_json TEXT NOT NULL,
                     value_sats INTEGER NOT NULL, script_type TEXT NOT NULL,
                     spent_by TEXT, spent_height INTEGER, PRIMARY KEY(txid, vout));
CREATE INDEX outputs_spent_by ON outputs(spent_by);
CREATE TABLE addr_tx(address TEXT NOT NULL, txid TEXT NOT NULL, height INTEGER NOT NULL,
                     idx INTEGER NOT NULL, value_sats INTEGER NOT NULL,
                     direction TEXT NOT NULL, PRIMARY KEY(address, txid));
CREATE INDEX addr_tx_height ON addr_tx(height);
CREATE TABLE counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""

# (txid, height, [(vout, address, value)], [(spent_txid, spent_vout)])
# A tiny chain that exercises every rule the wallet's validators enforce.
CHAIN = [
    ("11" * 32, 1, [(0, A, 5000000000)], []),
    ("22" * 32, 2, [(0, X, 2000000000), (1, B, 2999900000)], [("11" * 32, 0)]),
    ("33" * 32, 3, [(0, C, 5000000000)], []),
    ("44" * 32, 4, [(0, Y, 1000000000), (1, B, 1999800000)], [("22" * 32, 1)]),
    ("55" * 32, 5, [(0, C, 4999900000)], [("33" * 32, 0)]),
]
TIP_HEIGHT = 5
TIP_HASH = "bb" * 32


def build_indexer_db(path, chain=None, tip_height=None, tip_hash=None):
    chain = CHAIN if chain is None else chain
    tip_height = TIP_HEIGHT if tip_height is None else tip_height
    tip_hash = TIP_HASH if tip_hash is None else tip_hash
    conn = sqlite3.connect(path)
    conn.executescript(INDEXER_SCHEMA)
    for height, (txid, _h, outputs, _spends) in enumerate(
            [(c[0], c[1], c[2], c[3]) for c in chain], start=1):
        conn.execute("INSERT INTO blocks VALUES(?,?,?,?,?,?,?)",
                     (height, ("%02x" % height) * 32, "00" * 80, "00" * 32,
                      len(chain), 1700000000 + height * 600, 1.0))
    conn.execute("INSERT OR REPLACE INTO blocks VALUES(?,?,?,?,?,?,?)",
                 (tip_height, tip_hash, "00" * 80, "00" * 32, len(chain),
                  1700000000 + tip_height * 600, 1.0))
    nets = {}
    for txid, height, outputs, spends in chain:
        conn.execute("INSERT INTO txs VALUES(?,?,?,?)", (txid, height, 0, "01000000"))
        for vout, address, value in outputs:
            conn.execute("INSERT INTO outputs VALUES(?,?,?,?,?,NULL,NULL)",
                         (txid, vout, json.dumps([address]), value, "p2pkh"))
        for spent_txid, spent_vout in spends:
            row = conn.execute("SELECT addresses_json, value_sats FROM outputs"
                               " WHERE txid=? AND vout=?", (spent_txid, spent_vout)).fetchone()
            conn.execute("UPDATE outputs SET spent_by=?, spent_height=?"
                         " WHERE txid=? AND vout=?", (txid, height, spent_txid, spent_vout))
            for address in json.loads(row[0]):
                nets.setdefault((address, txid), [0, height, 0])[0] -= row[1]
        for vout, address, value in outputs:
            nets.setdefault((address, txid), [0, height, 0])[0] += value
    for (address, txid), (net, height, idx) in nets.items():
        conn.execute("INSERT INTO addr_tx VALUES(?,?,?,?,?,?)",
                     (address, txid, height, idx, abs(net), "in" if net >= 0 else "out"))
    conn.commit()
    conn.close()


class FakeNode(object):
    def __init__(self, block_count_value=TIP_HEIGHT, send_error=None,
                 mempool=None, send_txid=None):
        self.block_count_value = block_count_value
        self.send_error = send_error
        self.mempool = mempool or {}
        self.send_txid = send_txid
        self.sent = []

    def block_count(self):
        return self.block_count_value

    def send_raw(self, raw_hex):
        from maza_rot.node import NodeError
        self.sent.append(raw_hex)
        if self.send_error is not None:
            raise self.send_error
        return self.send_txid

    def raw_transaction(self, txid):
        from maza_rot.node import NodeError
        if txid in self.mempool:
            return self.mempool[txid]
        raise NodeError("No such mempool or blockchain transaction", -5)


class Config(object):
    coin = "MAZA"
    rot_id = "rot-test"
    max_addresses = 51
    max_request_bytes = 65536
    request_timeout = 5
    max_history_events = 2000
    checkpoint_count = 8
    ready_max_lag = 12
    accept_plaintext = True


class RotTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mazarot-")
        self.indexer_db = os.path.join(self.dir, "index.sqlite")
        build_indexer_db(self.indexer_db)
        self.store = RotStore(self.indexer_db)
        self.node = FakeNode()
        self.service = Service(Config(), self.store, self.node)

    def tearDown(self):
        self.store.close_thread_connection()
        shutil.rmtree(self.dir, ignore_errors=True)

    def ask(self, command, params, request_id="ab" * 16):
        return json.loads(self.service.handle_body("%s|%s|%s" % (request_id, command, params)))


class TestAddressPrimitives(unittest.TestCase):
    def test_p2pkh_script_and_version(self):
        self.assertEqual(base58.p2pkh_script(A),
                         "76a914" + base58.b58decode_check(A)[1].hex() + "88ac")
        self.assertTrue(base58.is_p2pkh_address(A))
        self.assertFalse(base58.is_p2pkh_address("1BoatSLRHtKNngkdXEeobR76b53LETtpyT"))

    def test_rejects_bad_checksum(self):
        with self.assertRaises(ValueError):
            base58.p2pkh_script(A[:-1] + ("1" if A[-1] != "1" else "2"))


class TestState(RotTestCase):
    def test_full_state_balances_and_order(self):
        body = self.ask("pubs", "%s,%s,%s" % (C, A, B))
        self.assertTrue(body["ok"])
        self.assertEqual(body["mode"], "full")
        self.assertEqual(body["height"], TIP_HEIGHT)
        self.assertEqual(body["blockHash"], TIP_HASH)
        self.assertEqual([s["address"] for s in body["addresses"]], [C, A, B])
        self.assertEqual(body["addresses"][0]["balance"], 4999900000)
        self.assertEqual(body["addresses"][1]["balance"], 0)
        self.assertEqual(body["addresses"][2]["balance"], 1999800000)
        self.assertEqual(body["balance"], 4999900000 + 0 + 1999800000)
        utxo = body["addresses"][2]["utxos"][0]
        self.assertEqual(utxo["txid"], "44" * 32)
        self.assertEqual(utxo["vout"], 1)
        self.assertEqual(utxo["height"], 4)
        self.assertEqual(utxo["scriptPubKey"], base58.p2pkh_script(B))
        self.assertEqual(utxo["confirmations"], TIP_HEIGHT - utxo["height"] + 1)

    def test_last_change_height(self):
        body = self.ask("pubs", "%s,%s,%s" % (A, B, C))
        self.assertEqual([s["lastChangeHeight"] for s in body["addresses"]], [2, 4, 5])

    def test_delta_returns_only_changed_and_omits_balance(self):
        body = self.ask("pubs", "%d;%s,%s,%s;2,4,-" % (4, A, B, C))
        self.assertTrue(body["ok"])
        self.assertEqual(body["mode"], "delta")
        self.assertNotIn("balance", body)
        self.assertEqual([s["address"] for s in body["addresses"]], [C])

    def test_delta_refuses_height_regression(self):
        body = self.ask("pubs", "%d;%s;2" % (TIP_HEIGHT + 1, A))
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "HEIGHT_REGRESSION")

    def test_rejects_invalid_address(self):
        body = self.ask("pubs", "1BoatSLRHtKNngkdXEeobR76b53LETtpyT")
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "INVALID_ADDRESS")

    def test_rejects_duplicate_addresses(self):
        body = self.ask("pubs", "%s,%s" % (A, A))
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "DUPLICATE_ADDRESS")


class TestHistory(RotTestCase):
    def test_in_and_out_events(self):
        body = self.ask("history", "%s,%s,%s" % (A, B, C))
        self.assertTrue(body["ok"])
        events = body["events"]
        self.assertEqual(len(events), 4)
        self.assertEqual([e["height"] for e in events], [1, 2, 3, 4])
        self.assertEqual([(e["direction"], e["txid"]) for e in events],
                         [("IN", "11" * 32), ("OUT", "22" * 32),
                          ("IN", "33" * 32), ("OUT", "44" * 32)])
        self.assertEqual(events[1]["value"], 2000000000)
        self.assertEqual(events[1]["address"], X)
        self.assertEqual(events[3]["address"], Y)

    def test_change_is_not_history(self):
        body = self.ask("history", "%s,%s,%s" % (A, B, C))
        keys = {(e["txid"], e["vout"]) for e in body["events"]}
        self.assertNotIn(("22" * 32, 1), keys)   # change to B
        self.assertNotIn(("44" * 32, 1), keys)   # change to B
        self.assertNotIn(("55" * 32, 0), keys)   # self-spend only

    def test_events_are_unique_and_ascending(self):
        events = self.ask("history", "%s,%s,%s" % (A, B, C))["events"]
        keys = [(e["txid"], e["vout"]) for e in events]
        self.assertEqual(len(keys), len(set(keys)))
        heights = [e["height"] for e in events]
        self.assertEqual(heights, sorted(heights))
        for event in events:
            self.assertGreaterEqual(event["timestamp"], 1)


class TestStatus(RotTestCase):
    def test_status_reports_ready_with_checkpoints(self):
        body = self.ask("status", "MAZA")
        self.assertTrue(body["ok"])
        self.assertTrue(body["ready"])
        self.assertFalse(body["recovering"])
        self.assertEqual(body["height"], TIP_HEIGHT)
        self.assertEqual(body["checkpoints"][str(TIP_HEIGHT)], TIP_HASH)
        self.assertTrue(1 <= len(body["checkpoints"]) <= 8)

    def test_status_honours_requested_checkpoints(self):
        body = self.ask("status", "MAZA,2,4")
        self.assertIn("2", body["checkpoints"])
        self.assertIn("4", body["checkpoints"])

    def test_recovering_when_node_is_far_ahead(self):
        self.service.node = FakeNode(block_count_value=TIP_HEIGHT + 500)
        body = self.ask("status", "MAZA")
        self.assertTrue(body["recovering"])
        self.assertFalse(body["ready"])

    def test_wrong_coin_rejected(self):
        body = self.ask("status", "EFL")
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "INVALID_COIN")


class TestTransactions(RotTestCase):
    def test_send_accepted(self):
        raw = "01000000" + "00" * 10
        expected = txid_of(raw)
        self.service.node = FakeNode(send_txid=expected)
        body = self.ask("send", raw)
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "ACCEPTED")
        self.assertEqual(body["txid"], expected)
        self.assertTrue(body["accepted"])

    def test_send_already_known(self):
        from maza_rot.node import NodeError
        raw = "01000000" + "00" * 10
        self.service.node = FakeNode(send_error=NodeError("Transaction already in block chain", -27))
        body = self.ask("send", raw)
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "KNOWN")

    def test_send_rejected_carries_rpc_reason(self):
        from maza_rot.node import NodeError
        raw = "01000000" + "00" * 10
        self.service.node = FakeNode(send_error=NodeError("bad-txns-inputs-missingorspent", -25))
        body = self.ask("send", raw)
        self.assertFalse(body["ok"])
        self.assertEqual(body["status"], "REJECTED")
        self.assertEqual(body["rpcCode"], -25)
        self.assertIn("missingorspent", body["rpcMessage"])

    def test_send_rejects_non_hex(self):
        body = self.ask("send", "zzzz")
        self.assertTrue(body["technical"])

    def test_txstatus_confirmed_from_index(self):
        body = self.ask("txstatus", "44" * 32)
        self.assertEqual(body["status"], "CONFIRMED")
        self.assertEqual(body["blockHeight"], 4)
        self.assertEqual(body["confirmations"], 2)

    def test_txstatus_mempool_from_node(self):
        self.service.node = FakeNode(mempool={"aa" * 32: {"txid": "aa" * 32, "vout": []}})
        body = self.ask("txstatus", "aa" * 32)
        self.assertEqual(body["status"], "MEMPOOL")

    def test_txstatus_unknown(self):
        body = self.ask("txstatus", "ee" * 32)
        self.assertEqual(body["status"], "UNKNOWN")

    def test_zeroconf_seen_and_mismatch(self):
        txid = "aa" * 32
        mempool = {txid: {"txid": txid, "vout": [
            {"value": 1.25, "scriptPubKey": {"addresses": [B]}}]}}
        self.service.node = FakeNode(mempool=mempool)
        seen = self.ask("zeroconf", "%s,%s,125000000" % (txid, B))
        self.assertEqual(seen["status"], "SEEN")
        self.assertEqual(seen["address"], B)
        self.assertEqual(seen["amountSats"], 125000000)
        mismatch = self.ask("zeroconf", "%s,%s,999" % (txid, B))
        self.assertEqual(mismatch["status"], "OUTPUT_MISMATCH")
        absent = self.ask("zeroconf", "%s,%s,125000000" % (txid, C))
        self.assertEqual(absent["status"], "NOT_SEEN")

    def test_zeroconf_confirmed(self):
        body = self.ask("zeroconf", "%s,%s,1000000000" % ("44" * 32, Y))
        self.assertEqual(body["status"], "CONFIRMED")


class TestProtocol(unittest.TestCase):
    def test_parse_line_rejects_short_id(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_line("abc|pubs|Mxxx", 65536)

    def test_parse_line_rejects_unknown_command(self):
        with self.assertRaises(protocol.ProtocolError) as ctx:
            protocol.parse_line("ab" * 16 + "|drop|", 65536)
        self.assertEqual(ctx.exception.code, "UNKNOWN_COMMAND")

    def test_ccp1_round_trip(self):
        token = "s3cret"
        tokens = {"wallet.example.org": token}
        body = "ab" * 16 + "|status|MAZA"
        timestamp = str(int(protocol.time.time()))
        import hashlib
        import hmac
        mac = hmac.new(token.encode(), ("CCP1|REQ|wallet.example.org|rot-test|%s|%s"
                                        % (timestamp, body)).encode(),
                       hashlib.sha256).hexdigest()
        raw = "CCP1|wallet.example.org|rot-test|%s|%s|%s" % (timestamp, mac, body)
        proxy_id, unwrapped = protocol.unwrap_request(raw, tokens)
        self.assertEqual(proxy_id, "wallet.example.org")
        self.assertEqual(unwrapped, body)
        wrapped = protocol.wrap_response(proxy_id, "rot-test", token, '{"ok":true}')
        self.assertTrue(wrapped.startswith("CCP1|wallet.example.org|rot-test|"))

    def test_ccp1_bad_mac_rejected(self):
        tokens = {"wallet.example.org": "s3cret"}
        raw = "CCP1|wallet.example.org|rot-test|%d|%s|%s" % (
            int(protocol.time.time()), "0" * 64, "ab" * 16 + "|status|MAZA")
        with self.assertRaises(protocol.ProtocolError) as ctx:
            protocol.unwrap_request(raw, tokens)
        self.assertEqual(ctx.exception.code, "BAD_REQUEST_MAC")


Z = "MPxpuXRTiiWCRNAiZXJLtLcRgvpvEzL6XV"   # second mnemonic, index 2 — external


class TestJudgeFindings(unittest.TestCase):
    """Regression pins for defects found in review — each one is a real bug."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mazarot-judge-")
        self.indexer_db = os.path.join(self.dir, "index.sqlite")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _service(self, chain=None, tip_height=None, node=None):
        build_indexer_db(self.indexer_db, chain=chain, tip_height=tip_height)
        store = RotStore(self.indexer_db)
        self.addCleanup(store.close_thread_connection)
        return Service(Config(), store, node)

    def ask(self, service, command, params):
        return json.loads(service.handle_body("%s|%s|%s" % ("ef" * 16, command, params)))

    def test_confirmed_zeroconf_checks_address_and_amount(self):
        service = self._service()
        ok = self.ask(service, "zeroconf", "%s,%s,1000000000" % ("44" * 32, Y))
        self.assertEqual(ok["status"], "CONFIRMED")
        wrong_amount = self.ask(service, "zeroconf", "%s,%s,999" % ("44" * 32, Y))
        self.assertEqual(wrong_amount["status"], "OUTPUT_MISMATCH")
        wrong_address = self.ask(service, "zeroconf", "%s,%s,1000000000" % ("44" * 32, C))
        self.assertEqual(wrong_address["status"], "NOT_SEEN")

    def test_external_output_spent_elsewhere_is_not_wallet_history(self):
        # Someone else spends the payment they received from us. Their later
        # transaction must never appear as our OUT activity.
        chain = list(CHAIN) + [("66" * 32, 6, [(0, Z, 1900000000)], [("22" * 32, 0)])]
        service = self._service(chain=chain, tip_height=6)
        events = self.ask(service, "history", "%s,%s,%s" % (A, B, C))["events"]
        self.assertEqual(len(events), 4)
        self.assertNotIn("66" * 32, [event["txid"] for event in events])

    def test_status_works_without_a_node(self):
        service = self._service(node=None)
        body = self.ask(service, "status", "MAZA")
        self.assertTrue(body["ok"])
        self.assertTrue(body["recovering"])
        self.assertFalse(body["ready"])
        self.assertEqual(body["height"], TIP_HEIGHT)


class TestRegistrationMac(unittest.TestCase):
    """The proxy signs its registration answers; we must verify before trusting."""

    def setUp(self):
        self.registration = Registration.__new__(Registration)
        self.registration.proxy_id = "wallet.example.org"
        self.registration.rot_id = "rot-1"
        self.registration.auth_token = "a" * 64
        self.registration.config = type("C", (), {"coin": "MAZA"})()
        self.registration.verified_responses = 0
        self.registration.rejected_responses = 0

    def _body(self, **overrides):
        body = {"ok": True, "protocol": 1, "proxyId": "wallet.example.org",
                "rotId": "rot-1", "coin": "MAZA", "status": "CANDIDATE",
                "expiresIn": 3600, "retryAfter": 0, "statusLatencyMs": 12,
                "messageSequence": 2, "messages": [
                    {"sequence": 1, "time": 1733000000, "code": "ROT_CANDIDATE",
                     "text": "Proxy changed ROT status from UNKNOWN to CANDIDATE"}],
                "timestamp": 1733000005}
        body.update(overrides)
        return body

    def _php_style_mac(self, body):
        """Literal re-implementation of proxy.php's signedRegistrationResponse."""
        ok = "1" if body.get("ok") else "0"
        digest = hashlib.sha256(
            json.dumps(body["messages"], separators=(",", ":")).encode()).hexdigest()
        message = "CCP1|REGISTRATION-RES|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s" % (
            body["proxyId"], body["rotId"], body["coin"], body["timestamp"], ok,
            body.get("status", ""), body.get("error", ""), body.get("nickname", ""),
            body.get("expiresIn", ""), body.get("retryAfter", ""),
            body.get("statusLatencyMs", ""), body.get("messageSequence", ""), digest,
            body.get("serverTime", ""))
        return hmac.new(b"a" * 64, message.encode(), hashlib.sha256).hexdigest()

    def test_valid_response_verifies(self):
        body = self._body()
        body["mac"] = self._php_style_mac(body)
        self.assertTrue(self.registration.verify_response(body))

    def test_tampered_status_is_rejected(self):
        body = self._body()
        body["mac"] = self._php_style_mac(body)
        body["status"] = "READY"          # attacker flips the status
        self.assertFalse(self.registration.verify_response(body))

    def test_tampered_message_is_rejected(self):
        body = self._body()
        body["mac"] = self._php_style_mac(body)
        body["messages"][0]["text"] = "Proxy approved this ROT"
        self.assertFalse(self.registration.verify_response(body))

    def test_missing_mac_is_rejected(self):
        self.assertFalse(self.registration.verify_response(self._body()))


class ScriptedRegistration(Registration):
    """Registration whose transport is a scripted list of (status, body)."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.proxy_id = "wallet.example.org"
        self.rot_id = "rot-1"
        self.auth_token = "a" * 64
        self.ack_sequence = 0
        self.clock_offset = 0.0
        self.status = "CANDIDATE"
        self.verified_responses = 0
        self.rejected_responses = 0
        self.registered_calls = 0
        self.config = type("C", (), {"coin": "MAZA"})()
        self.tokens = {self.proxy_id: self.auth_token}

    def _post(self, body):
        return self.answers.pop(0)

    def register(self):
        self.registered_calls += 1
        return True

    def _save(self):
        pass

    def signed(self, body):
        body = dict(body)
        body["mac"] = self.response_mac(body)
        return body


class TestHeartbeatTrust(unittest.TestCase):
    def test_unsigned_clock_skew_is_ignored(self):
        registration = ScriptedRegistration([(409, {"ok": False, "error": "CLOCK_SKEW",
                                                    "serverTime": int(time.time()) + 3600})])
        self.assertFalse(registration.heartbeat())
        self.assertEqual(registration.clock_offset, 0.0)

    def test_signed_clock_skew_is_applied(self):
        body = {"ok": False, "protocol": 1, "proxyId": "wallet.example.org",
                "rotId": "rot-1", "coin": "MAZA", "status": "CANDIDATE",
                "error": "CLOCK_SKEW", "expiresIn": 3600, "retryAfter": 0,
                "messageSequence": 0, "messages": [],
                "serverTime": int(time.time()) + 300, "timestamp": int(time.time())}
        registration = ScriptedRegistration([])
        registration.answers = [(409, registration.signed(body))]
        self.assertTrue(registration.heartbeat())
        self.assertGreater(registration.clock_offset, 200)

    def test_unsigned_ack_reset_is_ignored(self):
        registration = ScriptedRegistration([(400, {"ok": False,
                                                    "error": "INVALID_MESSAGE_ACK"})])
        registration.ack_sequence = 7
        self.assertFalse(registration.heartbeat())
        self.assertEqual(registration.ack_sequence, 7)

    def test_unsigned_status_body_is_ignored(self):
        registration = ScriptedRegistration([(200, {"ok": True, "status": "READY",
                                                    "messageSequence": 9, "messages": []})])
        registration.ack_sequence = 3
        self.assertFalse(registration.heartbeat())
        self.assertEqual(registration.status, "CANDIDATE")
        self.assertEqual(registration.ack_sequence, 3)
        self.assertEqual(registration.rejected_responses, 1)

    def test_unsigned_not_found_triggers_registration_only(self):
        registration = ScriptedRegistration([(404, {"ok": False,
                                                    "error": "REGISTRATION_NOT_FOUND"})])
        self.assertTrue(registration.heartbeat())
        self.assertEqual(registration.registered_calls, 1)
        # nothing else from the unsigned body is applied
        self.assertEqual(registration.status, "CANDIDATE")
        self.assertEqual(registration.ack_sequence, 0)

    def test_tampered_heartbeat_is_ignored(self):
        body = {"ok": True, "protocol": 1, "proxyId": "wallet.example.org",
                "rotId": "rot-1", "coin": "MAZA", "status": "READY",
                "expiresIn": 3600, "retryAfter": 0, "statusLatencyMs": 5,
                "messageSequence": 4, "messages": [], "timestamp": int(time.time())}
        registration = ScriptedRegistration([])
        signed = registration.signed(body)
        signed["status"] = "ENDED"
        registration.answers = [(200, signed)]
        self.assertFalse(registration.heartbeat())
        self.assertEqual(registration.status, "CANDIDATE")
        self.assertEqual(registration.rejected_responses, 1)


class TestDeploymentDocumentation(unittest.TestCase):
    """The documented environment must actually pass Config validation."""

    def test_readme_environment_is_valid(self):
        import re
        readme = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "deploy", "maza", "README.md")
        with open(readme) as handle:
            text = handle.read()
        block = text.split("`/etc/maza-rot.env`", 1)[1]
        block = block.split("```", 2)[1]
        values = {}
        for line in block.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
        self.assertIn("MAZA_ROT_ID", values)
        self.assertIn("MAZA_ROT_NICKNAME", values)

        import importlib
        config_module = importlib.import_module("maza_rot.config")
        saved = {key: os.environ.get(key) for key in values}
        try:
            os.environ.update(values)
            config = config_module.Config()   # must not raise
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertRegex(config.rot_id, r"^[0-9a-f]{32}$")
        self.assertRegex(config.nickname, r"^[A-Za-z0-9._-]{1,32}$")
        self.assertRegex(config.version, r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,31}$")


class TestTcpServer(RotTestCase):
    def test_end_to_end_over_socket(self):
        server = RotServer(("127.0.0.1", 0), self.service)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            client = socket.create_connection((host, port), timeout=5)
            client.sendall(("%s|pubs|%s\n" % ("cd" * 16, A)).encode())
            chunks = b""
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                chunks += chunk
            client.close()
            body = json.loads(chunks.decode().strip())
            self.assertTrue(body["ok"])
            self.assertEqual(body["addresses"][0]["address"], A)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_malformed_request_gets_json_error(self):
        server = RotServer(("127.0.0.1", 0), self.service)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            client = socket.create_connection((host, port), timeout=5)
            client.sendall(b"garbage\n")
            chunks = b""
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                chunks += chunk
            client.close()
            body = json.loads(chunks.decode().strip())
            self.assertFalse(body["ok"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
