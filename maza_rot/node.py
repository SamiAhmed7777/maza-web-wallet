"""MAZA node RPC client (stdlib only) — broadcast, mempool, raw lookups.

Credentials come either from environment variables or from the node's own
maza.conf, which is parsed directly (the same shape the mobile-wallet skill
documents: rpcbind/rpcport/rpcuser/rpcpassword; a 0.0.0.0 or empty rpcbind
means loopback). Nothing here is ever logged.
"""

import base64
import json
import os
import urllib.error
import urllib.request


class NodeError(Exception):
    def __init__(self, message, code=None):
        Exception.__init__(self, message)
        self.code = code


def _read_conf(path):
    values = {}
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


class NodeClient(object):
    def __init__(self, conf_path="", url="", user="", password="", timeout=8):
        self.timeout = timeout
        if url:
            self.url = url
            self.user = user
            self.password = password
        else:
            conf = _read_conf(conf_path)
            host = conf.get("rpcbind", "") or "127.0.0.1"
            if host in ("0.0.0.0", "::", "[::]"):
                host = "127.0.0.1"
            port = conf.get("rpcport", "12832")
            self.url = "http://%s:%s" % (host, port)
            self.user = conf.get("rpcuser", "")
            self.password = conf.get("rpcpassword", "")
        if not self.user or not self.password:
            raise NodeError("node RPC credentials not found")

    def call(self, method, *params):
        payload = json.dumps({"jsonrpc": "1.0", "id": "maza-rot",
                              "method": method, "params": list(params)}).encode("utf-8")
        request = urllib.request.Request(self.url, data=payload, method="POST")
        token = base64.b64encode(("%s:%s" % (self.user, self.password)).encode("utf-8"))
        request.add_header("Authorization", "Basic " + token.decode("ascii"))
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            body = error.read()
            try:
                parsed = json.loads(body.decode("utf-8"))
                err = parsed.get("error") or {}
                raise NodeError(str(err.get("message", "rpc error")), err.get("code"))
            except (ValueError, AttributeError):
                raise NodeError("rpc http %s" % error.code)
        except urllib.error.URLError as error:
            raise NodeError("rpc unreachable: %s" % error.reason)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except ValueError:
            raise NodeError("rpc returned non-JSON")
        if parsed.get("error"):
            err = parsed["error"]
            raise NodeError(str(err.get("message", "rpc error")), err.get("code"))
        return parsed.get("result")

    # ------------------------------------------------------------ operations

    def send_raw(self, raw_hex):
        return self.call("sendrawtransaction", raw_hex)

    def raw_transaction(self, txid):
        """Mempool-capable lookup. Without txindex this only answers for
        mempool transactions — which is exactly what zeroconf needs."""
        return self.call("getrawtransaction", txid, True)

    def block_count(self):
        return int(self.call("getblockcount"))
