"""The ROT service: request handling and the line-oriented TCP server.

One request line per connection, one JSON line back, then close. Every
handler is wrapped in a catch-all so a bug can never drop a connection
without an answer — the proxy reads until EOF and treats a silent close as a
network failure, which hides the real cause.
"""

import logging
import socketserver
import traceback

from . import base58, protocol
from .node import NodeError

log = logging.getLogger("maza_rot.service")

MAZA_PUBKEY_VERSION = 50


def txid_of(raw_hex):
    import hashlib
    raw = bytes.fromhex(raw_hex)
    return hashlib.sha256(hashlib.sha256(raw).digest()).digest()[::-1].hex()


class Service(object):
    def __init__(self, config, store, node):
        self.config = config
        self.store = store
        self.node = node
        self.tokens = {}
        self.rot_id = config.rot_id

    # ------------------------------------------------------------ dispatch

    def handle_body(self, body):
        """Handle one unwrapped request body; returns the JSON text."""
        request_id = None
        try:
            request_id, command, params = protocol.parse_line(
                body, self.config.max_request_bytes)
            handler = getattr(self, "cmd_" + command)
            return protocol.dumps(handler(request_id, params))
        except protocol.ProtocolError as error:
            return protocol.dumps(self._error(error.request_id or request_id, error.code))
        except Exception:
            log.error("handler failure:\n%s", traceback.format_exc())
            return protocol.dumps(self._error(request_id, "INTERNAL"))

    def _error(self, request_id, code, technical=False):
        body = {"ok": False, "id": request_id, "coin": self.config.coin, "error": code}
        if technical:
            body["technical"] = True
            body["status"] = "REJECTED"
        return body

    def _technical(self, request_id, code, **extra):
        body = {"ok": False, "id": request_id, "coin": self.config.coin,
                "technical": True, "status": "REJECTED", "error": code}
        body.update(extra)
        return body

    # ------------------------------------------------------------ status

    def cmd_status(self, request_id, params):
        fields = params.split(",") if params else []
        coin = fields[0] if fields else ""
        if coin != self.config.coin:
            raise protocol.ProtocolError("INVALID_COIN", request_id)
        heights = []
        for value in fields[1:]:
            if not value.isdigit():
                raise protocol.ProtocolError("MALFORMED_STATUS", request_id)
            heights.append(int(value))
        tip = self.store.tip()
        if tip is None:
            return {"ok": True, "id": request_id, "coin": self.config.coin,
                    "ready": False, "recovering": True, "height": 0,
                    "blockHash": "0" * 64, "checkpoints": {}}
        checkpoints = self.store.checkpoints(heights[: self.config.checkpoint_count - 1])
        if not checkpoints:
            checkpoints = {tip["height"]: tip["hash"]}
        lag = self._height_lag(tip["height"])
        recovering = lag is None or lag > self.config.ready_max_lag
        return {"ok": True, "id": request_id, "coin": self.config.coin,
                "ready": not recovering, "recovering": recovering,
                "height": tip["height"], "blockHash": tip["hash"],
                "checkpoints": checkpoints}

    def _height_lag(self, height):
        """Distance between the index tip and the node tip, or None if unknown.

        None means "cannot prove we are current", which the status answer
        reports as recovering — the fail-closed direction. `maza_rot status`
        runs without a node on purpose.
        """
        if self.node is None:
            return None
        try:
            node_height = self.node.block_count()
        except NodeError:
            return None
        return max(0, node_height - height)

    # ------------------------------------------------------------ pubs

    def cmd_pubs(self, request_id, params):
        addresses, delta = protocol.parse_pubs(params, self.config.max_addresses)
        for address in addresses:
            if not base58.is_p2pkh_address(address, MAZA_PUBKEY_VERSION):
                raise protocol.ProtocolError("INVALID_ADDRESS", request_id)
        tip = self.store.tip()
        if tip is None:
            raise protocol.ProtocolError("NO_CHAIN_DATA", request_id)
        height = tip["height"]
        if delta is not None and height < delta["height"]:
            raise protocol.ProtocolError("HEIGHT_REGRESSION", request_id)

        states = []
        for address in addresses:
            script = base58.p2pkh_script(address, MAZA_PUBKEY_VERSION)
            states.append(self.store.address_state(address, height, script))

        if delta is None:
            return {"ok": True, "id": request_id, "coin": self.config.coin,
                    "height": height, "blockHash": tip["hash"], "mode": "full",
                    "balance": sum(state["balance"] for state in states),
                    "addresses": states}

        changed = []
        for state, marker in zip(states, delta["changes"]):
            if state["lastChangeHeight"] != marker:
                changed.append(state)
        return {"ok": True, "id": request_id, "coin": self.config.coin,
                "height": height, "blockHash": tip["hash"], "mode": "delta",
                "addresses": changed}

    # ------------------------------------------------------------ history

    def cmd_history(self, request_id, params):
        addresses = protocol._split_addresses(params, self.config.max_addresses)
        for address in addresses:
            if not base58.is_p2pkh_address(address, MAZA_PUBKEY_VERSION):
                raise protocol.ProtocolError("INVALID_ADDRESS", request_id)
        tip = self.store.tip()
        if tip is None:
            raise protocol.ProtocolError("NO_CHAIN_DATA", request_id)
        events = self.store.history(addresses, tip["height"],
                                    self.config.max_history_events)
        return {"ok": True, "id": request_id, "coin": self.config.coin,
                "height": tip["height"], "blockHash": tip["hash"], "events": events}

    # ------------------------------------------------------------ send

    def cmd_send(self, request_id, params):
        raw_hex = params.strip()
        if (not raw_hex or len(raw_hex) % 2 or len(raw_hex) > 130000
                or any(c not in "0123456789abcdefABCDEF" for c in raw_hex)):
            return self._technical(request_id, "INVALID_RAW_TRANSACTION")
        raw_hex = raw_hex.lower()
        txid = txid_of(raw_hex)
        try:
            accepted_txid = self.node.send_raw(raw_hex)
        except NodeError as error:
            message = str(error)
            lowered = message.lower()
            if error.code in (-27, -25) and ("already" in lowered or "known" in lowered):
                return {"ok": True, "id": request_id, "coin": self.config.coin,
                        "technical": False, "status": "KNOWN", "txid": txid,
                        "accepted": True}
            if error.code == -27:
                return {"ok": True, "id": request_id, "coin": self.config.coin,
                        "technical": False, "status": "KNOWN", "txid": txid,
                        "accepted": True}
            return {"ok": False, "id": request_id, "coin": self.config.coin,
                    "technical": False, "status": "REJECTED", "txid": txid,
                    "accepted": False, "error": message[:512],
                    "rpcCode": error.code, "rpcMessage": message[:512]}
        except Exception:
            log.error("broadcast failure:\n%s", traceback.format_exc())
            return self._technical(request_id, "BROADCAST_FAILED", txid=txid)
        if isinstance(accepted_txid, str) and accepted_txid and accepted_txid != txid:
            return self._technical(request_id, "TXID_MISMATCH", txid=txid)
        return {"ok": True, "id": request_id, "coin": self.config.coin,
                "technical": False, "status": "ACCEPTED", "txid": txid,
                "accepted": True}

    # ------------------------------------------------------------ txstatus

    def cmd_txstatus(self, request_id, params):
        txid = params.strip().lower()
        if not protocol.is_hex64(txid):
            return self._technical(request_id, "INVALID_TRANSACTION_ID")
        tip = self.store.tip()
        height = tip["height"] if tip else 0

        confirmed = self.store.transaction(txid)
        if confirmed is not None:
            confirmations = max(0, height - confirmed["height"] + 1)
            return {"ok": True, "id": request_id, "coin": self.config.coin,
                    "technical": False, "status": "CONFIRMED", "txid": txid,
                    "confirmed": True, "blockHeight": confirmed["height"],
                    "confirmations": confirmations, "height": height,
                    "blockHash": confirmed["blockhash"]}

        try:
            mempool = self.node.raw_transaction(txid)
        except NodeError:
            mempool = None
        if mempool is not None:
            return {"ok": True, "id": request_id, "coin": self.config.coin,
                    "technical": False, "status": "MEMPOOL", "txid": txid,
                    "confirmed": False, "height": height}
        return {"ok": True, "id": request_id, "coin": self.config.coin,
                "technical": False, "status": "UNKNOWN", "txid": txid,
                "confirmed": False, "height": height}

    # ------------------------------------------------------------ zeroconf

    def cmd_zeroconf(self, request_id, params):
        fields = params.split(",")
        if len(fields) != 3:
            return self._technical(request_id, "MALFORMED_ZEROCONF")
        txid, address, amount_text = fields[0].lower(), fields[1], fields[2]
        if not protocol.is_hex64(txid) or not amount_text.isdigit():
            return self._technical(request_id, "MALFORMED_ZEROCONF")
        amount = int(amount_text)
        if amount <= 0 or not base58.is_p2pkh_address(address, MAZA_PUBKEY_VERSION):
            return self._technical(request_id, "MALFORMED_ZEROCONF")

        base = {"ok": True, "id": request_id, "coin": self.config.coin,
                "technical": False, "txid": txid, "address": address,
                "amountSats": amount}

        confirmed = self.store.transaction(txid)
        if confirmed is not None:
            # Being on chain is not the same as paying this address this
            # amount: check the outputs before claiming CONFIRMED.
            paid = False
            matched = False
            for _vout, addresses, value in self.store.tx_outputs(txid):
                if address in addresses:
                    paid = True
                    if value == amount:
                        matched = True
            if matched:
                base.update({"status": "CONFIRMED", "confirmed": True,
                             "blockHeight": confirmed["height"]})
            elif paid:
                base.update({"status": "OUTPUT_MISMATCH", "confirmed": True,
                             "blockHeight": confirmed["height"]})
            else:
                base.update({"status": "NOT_SEEN", "confirmed": True,
                             "blockHeight": confirmed["height"]})
            return base

        try:
            mempool = self.node.raw_transaction(txid)
        except NodeError:
            mempool = None
        if mempool is None:
            base.update({"status": "NOT_SEEN", "confirmed": False})
            return base
        matched = False
        paid = False
        for output in mempool.get("vout", []):
            script = output.get("scriptPubKey", {})
            addresses = script.get("addresses") or ([script["address"]] if script.get("address") else [])
            if address in addresses:
                paid = True
                if int(round(float(output.get("value", 0)) * 100000000)) == amount:
                    matched = True
        if matched:
            base.update({"status": "SEEN", "confirmed": False})
        elif paid:
            base.update({"status": "OUTPUT_MISMATCH", "confirmed": False})
        else:
            base.update({"status": "NOT_SEEN", "confirmed": False})
        return base


class RotRequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        service = self.server.service
        self.connection.settimeout(service.config.request_timeout)
        raw = b""
        try:
            while b"\n" not in raw and len(raw) <= service.config.max_request_bytes:
                chunk = self.connection.recv(4096)
                if not chunk:
                    break
                raw += chunk
            text = raw.decode("utf-8", "replace").split("\n", 1)[0].strip()
            if not text:
                return
            proxy_id = None
            token = None
            if text.startswith("CCP1|"):
                try:
                    proxy_id, body = protocol.unwrap_request(text, service.tokens)
                    token = service.tokens[proxy_id]
                except protocol.ProtocolError as error:
                    self._send(protocol.dumps({"ok": False, "id": None,
                                               "coin": service.config.coin,
                                               "error": error.code}))
                    return
            elif service.config.accept_plaintext:
                body = text
            else:
                self._send(protocol.dumps({"ok": False, "id": None,
                                           "coin": service.config.coin,
                                           "error": "WRAPPER_REQUIRED"}))
                return
            response = service.handle_body(body)
            if proxy_id is not None and token:
                response = protocol.wrap_response(proxy_id, service.rot_id, token, response)
            self._send(response)
        except Exception:
            log.error("connection failure:\n%s", traceback.format_exc())
        finally:
            service.store.close_thread_connection()

    def _send(self, text):
        self.connection.sendall((text + "\n").encode("utf-8"))


class RotServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, service):
        socketserver.ThreadingTCPServer.__init__(self, address, RotRequestHandler)
        self.service = service
