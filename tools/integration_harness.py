#!/usr/bin/env python3
"""End-to-end harness: wallet proxy  <->  MAZA ROT  <->  indexer database.

Starts three things on loopback, then drives the proxy exactly as the browser
wallet does:

  1. a synthetic indexer database (the real maza_indexer schema),
  2. a stand-in MAZA node (JSON-RPC: getblockcount),
  3. the MAZA ROT, and
  4. `php -S` serving the real proxy.php with a MAZA operator configuration.

Every assertion is a claim the proxy's own validators enforce, so a pass here
means the wire contract is satisfied — not merely that our code ran.

Usage: python3 tools/integration_harness.py
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import test_maza_rot as fixture  # noqa: E402

A, B, C, X, Y = fixture.A, fixture.B, fixture.C, fixture.X, fixture.Y
TIP = fixture.TIP_HEIGHT
TIP_HASH = fixture.TIP_HASH

failures = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + ((" :: " + str(detail)) if detail and not condition else ""))
    if not condition:
        failures.append(name)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeNode(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        method = request.get("method")
        if method == "getblockcount":
            result = TIP
        elif method == "sendrawtransaction":
            result = None
        else:
            result = None
        body = json.dumps({"result": result, "error": None, "id": request.get("id")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def post(url, payload, timeout=20):
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode() or "{}")


def main():
    work = tempfile.mkdtemp(prefix="maza-int-")
    indexer_db = os.path.join(work, "index.sqlite")
    fixture.build_indexer_db(indexer_db)

    # Start from a clean proxy state: registration failures are remembered per
    # source IP with a cooldown, so a stale registry would poison the next run.
    proxy_dir = os.path.join(ROOT, "CC-PROXY")
    shutil.rmtree(proxy_dir, ignore_errors=True)
    os.makedirs(proxy_dir, exist_ok=True)
    config_path = os.path.join(proxy_dir, "operator-config.json")
    node_port = free_port()
    rot_port = free_port()
    php_port = free_port()

    with open(config_path, "w") as handle:
        json.dump({
            "schemaVersion": 1,
            "publicUrl": "https://maza.test/proxy.php",
            "acceptedCoins": ["MAZA"],
            "primaryCoin": "MAZA",
            "acceptsRegistrations": True,
            "registrationCapacity": 5,
            "primaryReserve": 0,
            "pinnedLegacyRots": {"MAZA": [
                {"nickname": "maza-rot-test", "host": "127.0.0.1", "port": rot_port}
            ]},
        }, handle)
    os.chmod(config_path, 0o644)

    # proxy.php requires HTTPS for registration; this router sets the flag the
    # proxy checks — exactly what a TLS-terminating front door does.
    router_path = os.path.join(ROOT, "cc", "router.php")
    with open(router_path, "w") as handle:
        handle.write("<?php\n$_SERVER['HTTPS']='on';\nrequire __DIR__.'/proxy.php';\n")

    node = HTTPServer(("127.0.0.1", node_port), FakeNode)
    threading.Thread(target=node.serve_forever, daemon=True).start()

    env = dict(os.environ)
    env.update({
        "MAZA_ROT_BIND": "127.0.0.1:%d" % rot_port,
        "MAZA_ROT_INDEXER_DB": indexer_db,
        "MAZA_ROT_RPC_URL": "http://127.0.0.1:%d" % node_port,
        "MAZA_ROT_RPC_USER": "u",
        "MAZA_ROT_RPC_PASSWORD": "p",
        "MAZA_ROT_ACCEPT_PLAINTEXT": "1",
        "MAZA_ROT_STATE_FILE": os.path.join(work, "state.json"),
        "MAZA_ROT_PROXY_URL": "http://127.0.0.1:%d/proxy.php" % php_port,
        "MAZA_ROT_HEARTBEAT_INTERVAL": "10",
        "MAZA_ROT_ALLOW_HTTP_PROXY": "1",
        "PYTHONPATH": ROOT,
    })
    rot = subprocess.Popen([sys.executable, "-m", "maza_rot", "serve"], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    php = subprocess.Popen(["php", "-S", "127.0.0.1:%d" % php_port,
                            "-t", os.path.join(ROOT, "cc"), router_path],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    proxy_url = "http://127.0.0.1:%d/proxy.php" % php_port
    try:
        deadline = time.time() + 15
        ready = False
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", rot_port), timeout=1):
                    ready = True
                    break
            except OSError:
                time.sleep(0.2)
        check("ROT accepted a TCP connection", ready)

        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(proxy_url, data=b"{}", timeout=2)
                break
            except Exception:
                time.sleep(0.2)

        # ---------------------------------------------------- registration
        # The ROT registered itself on start (protocol 1) and the proxy probed
        # it; wait for the coin to become routeable. From that point the
        # registered record replaces the pinned one, so every request and
        # response is CCP1-wrapped and MAC-verified on both sides.
        deadline = time.time() + 25
        status, body = 0, {}
        while time.time() < deadline:
            status, body = post(proxy_url, {"operation": "state", "coin": "MAZA",
                                            "addresses": [A, B, C]})
            if status == 200:
                break
            time.sleep(0.5)
        state_file = os.path.join(work, "state.json")
        registration = {}
        if os.path.exists(state_file):
            with open(state_file) as handle:
                registration = json.load(handle)
        check("ROT registered with the proxy (state file holds a token)",
              bool(registration.get("authToken")) and bool(registration.get("proxyId")),
              registration.get("proxyId"))

        # The proxy probes a new registration over TCP with a CCP1-wrapped
        # status request. A recorded lastHeight means that round trip worked:
        # our unwrap, verify, answer and re-wrap were all accepted.
        record = {}
        rots_dir = os.path.join(proxy_dir, "coins", "MAZA", "rots")
        if os.path.isdir(rots_dir):
            for name in os.listdir(rots_dir):
                if name.endswith(".json"):
                    with open(os.path.join(rots_dir, name)) as handle:
                        record = json.load(handle)
        check("proxy probed the registered ROT over the CCP1 frame",
              record.get("lastHeight") == TIP and (record.get("lastStatusAt") or 0) > 0,
              {k: record.get(k) for k in ("status", "lastHeight", "lastStatusAt")})
        check("registered record identity matches the ROT",
              record.get("rotId") == registration.get("rotId"), record.get("rotId"))

        # The registered record stays CANDIDATE here on purpose: the proxy's
        # accepted checkpoint is the real chain anchor (height 3062000) and this
        # synthetic chain is five blocks tall, so it cannot be compared or
        # promoted. The pinned legacy entry below is what serves the data path.
        check("state is served through the pinned ROT", status == 200, (status, body))

        # ---------------------------------------------------------- state
        status, body = post(proxy_url, {"operation": "state", "coin": "MAZA",
                                        "addresses": [A, B, C]})
        check("state returns 200", status == 200, body)
        check("state ok/coin/height",
              body.get("ok") is True and body.get("coin") == "MAZA"
              and body.get("height") == TIP, body)
        check("state blockHash is the index tip", body.get("blockHash") == TIP_HASH, body.get("blockHash"))
        balances = [a["balance"] for a in body.get("addresses", [])]
        check("state balances", balances == [0, 1999800000, 4999900000], balances)
        check("state total balance", body.get("balance") == 1999800000 + 4999900000, body.get("balance"))
        check("state observers reported", body.get("zeroConfirmationObservers") == 1,
              body.get("zeroConfirmationObservers"))

        # ---------------------------------------------------------- delta
        status, delta = post(proxy_url, {"operation": "state", "coin": "MAZA",
                                         "addresses": [A, B, C], "height": 4,
                                         "lastChangeHeights": [2, 4, None]})
        check("delta returns 200", status == 200, delta)
        check("delta only carries the changed address",
              [a["address"] for a in delta.get("addresses", [])] == [C],
              [a.get("address") for a in delta.get("addresses", [])])

        # ---------------------------------------------------------- history
        status, history = post(proxy_url, {"operation": "history", "coin": "MAZA",
                                           "addresses": [A, B, C]})
        check("history returns 200", status == 200, history)
        events = history.get("events", [])
        check("history event count", len(events) == 4, len(events))
        check("history directions",
              [(e["direction"], e["height"]) for e in events]
              == [("IN", 1), ("OUT", 2), ("IN", 3), ("OUT", 4)], events)

        # ---------------------------------------------------------- status
        status, txstatus = post(proxy_url, {"operation": "transactionStatus",
                                            "coin": "MAZA", "txid": "44" * 32})
        check("transactionStatus returns 200", status == 200, txstatus)
        check("transactionStatus CONFIRMED", txstatus.get("status") == "CONFIRMED", txstatus)
        check("transactionStatus confirmations", txstatus.get("confirmations") == 2, txstatus)

        # ---------------------------------------------------------- zeroconf
        status, zc = post(proxy_url, {"operation": "zeroConfirmation", "coin": "MAZA",
                                      "txid": "44" * 32, "address": Y,
                                      "amountSats": 1000000000})
        check("zeroConfirmation returns 200", status == 200, zc)
        check("zeroConfirmation CONFIRMED", zc.get("status") == "CONFIRMED", zc)

        # ---------------------------------------------------------- guards
        status, bad = post(proxy_url, {"operation": "state", "coin": "MAZA",
                                       "addresses": ["1BoatSLRHtKNngkdXEeobR76b53LETtpyT"]})
        check("foreign-version address rejected", status == 400, (status, bad))

        status, bad = post(proxy_url, {"operation": "state", "coin": "EFL",
                                       "addresses": [A]})
        check("coin not accepted by this proxy is rejected", status == 400, (status, bad))
    finally:
        for process in (rot, php):
            process.terminate()
        for process in (rot, php):
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        node.shutdown()
        try:
            os.unlink(os.path.join(ROOT, "cc", "router.php"))
        except OSError:
            pass
        if failures and rot.stdout is not None:
            try:
                print("\n--- ROT output ---")
                print(rot.stdout.read().decode()[-3000:])
            except Exception:
                pass
        shutil.rmtree(work, ignore_errors=True)

    print("\n" + ("ALL INTEGRATION CHECKS PASSED" if not failures
                  else "%d CHECK(S) FAILED: %s" % (len(failures), ", ".join(failures))))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
