#!/usr/bin/env python3
"""Full-stack UI check: browser wallet -> proxy.php -> MAZA ROT -> indexer DB.

Brings up the real wallet page over TLS in front of the real proxy.php, with
the MAZA ROT serving a synthetic chain, then reads the balance the wallet
renders for the pinned test mnemonic.

Expected balance for the fixture chain: 0 + 19.998 + 49.999 = 69.997 MAZA
(addresses at indices 0, 1 and 10 are funded/spent exactly as the fixture
defines; the external recipients come from a second mnemonic so they are not
inside the wallet's 0..10 derivation window).

Usage: python3 tools/ui_e2e.py
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import test_maza_rot as fixture  # noqa: E402

MNEMONIC = fixture.MNEMONIC if hasattr(fixture, "MNEMONIC") else (
    "abandon abandon abandon abandon abandon abandon abandon abandon "
    "abandon abandon abandon about")
EXPECTED = "69.9997"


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
        result = fixture.TIP_HEIGHT if request.get("method") == "getblockcount" else None
        body = json.dumps({"result": result, "error": None, "id": request.get("id")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    from playwright.sync_api import sync_playwright

    work = tempfile.mkdtemp(prefix="maza-e2e-")
    indexer_db = os.path.join(work, "index.sqlite")
    fixture.build_indexer_db(indexer_db)

    # The wallet force-upgrades http: to https:, so the test server needs TLS.
    cert = os.path.join(work, "cert.pem")
    key = os.path.join(work, "key.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", key,
                    "-out", cert, "-days", "1", "-nodes", "-subj", "/CN=127.0.0.1"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    proxy_dir = os.path.join(ROOT, "CC-PROXY")
    os.makedirs(proxy_dir, exist_ok=True)
    node_port, rot_port, php_port, tls_port = (free_port() for _ in range(4))
    with open(os.path.join(proxy_dir, "operator-config.json"), "w") as handle:
        json.dump({
            "schemaVersion": 1,
            "publicUrl": "https://maza.test/proxy.php",
            "acceptedCoins": ["MAZA"], "primaryCoin": "MAZA",
            "acceptsRegistrations": False,
            "pinnedLegacyRots": {"MAZA": [
                {"nickname": "maza-rot-test", "host": "127.0.0.1", "port": rot_port}]},
        }, handle)
    os.chmod(os.path.join(proxy_dir, "operator-config.json"), 0o644)

    node = HTTPServer(("127.0.0.1", node_port), FakeNode)
    threading.Thread(target=node.serve_forever, daemon=True).start()

    env = dict(os.environ)
    env.update({
        "MAZA_ROT_BIND": "127.0.0.1:%d" % rot_port,
        "MAZA_ROT_INDEXER_DB": indexer_db,
        "MAZA_ROT_RPC_URL": "http://127.0.0.1:%d" % node_port,
        "MAZA_ROT_RPC_USER": "u", "MAZA_ROT_RPC_PASSWORD": "p",
        "MAZA_ROT_ACCEPT_PLAINTEXT": "1",
        "MAZA_ROT_STATE_FILE": os.path.join(work, "state.json"),
        "PYTHONPATH": ROOT,
    })
    processes = [
        subprocess.Popen([sys.executable, "-m", "maza_rot", "serve"], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        subprocess.Popen(["php", "-S", "127.0.0.1:%d" % php_port, "-t",
                          os.path.join(ROOT, "cc")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "https_dev_server.py"),
                          os.path.join(ROOT, "cc"), str(tls_port),
                          cert, key,
                          "http://127.0.0.1:%d" % php_port],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    ]

    url = "https://127.0.0.1:%d/index.html" % tls_port
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", tls_port), timeout=1):
                    break
            except OSError:
                time.sleep(0.2)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path="/usr/bin/google-chrome",
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            context = browser.new_context(viewport={"width": 1200, "height": 900},
                                          ignore_https_errors=True)
            # Seed the wallet BEFORE any app script runs: the wallet binds its
            # session to the mnemonic at boot, so replacing it afterwards is
            # (correctly) refused as a session mismatch.
            context.add_init_script(
                "try { localStorage.setItem('bip39', %s); } catch (e) {}"
                % json.dumps(MNEMONIC))
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(url, wait_until="load", timeout=30000)
            page.wait_for_timeout(3000)

            result = page.evaluate("""async () => {
              const combo = document.getElementById('comboSupported');
              combo.value = 'maza';
              combo.dispatchEvent(new Event('change', {bubbles: true}));
              // The app schedules its own refresh; wait for it rather than
              // racing it with a second request.
              const deadline = Date.now() + 15000;
              while (Date.now() < deadline) {
                if (walletState.status === 'ready' && walletState.coin === 'maza') break;
                await new Promise(r => setTimeout(r, 300));
              }
              const diag = {};
              try {
                diag.sessionMatches = (typeof tabWalletContextMatches === 'function') ? tabWalletContextMatches() : null;
                diag.sessionDisabled = (typeof walletSessionDisabled !== 'undefined') ? walletSessionDisabled : null;
                diag.bip39 = (localStorage.getItem('bip39') || '').slice(0, 30);
                diag.storageId = localStorage.getItem('efl-wallet-storage-id') || localStorage.getItem('walletStorageId') || null;
                const resp = await fetch('./proxy.php', {method:'POST', headers:{'Content-Type':'application/json'},
                  body: JSON.stringify({operation:'state', coin:'MAZA', addresses:[deriveCoinAddress(localStorage.getItem('bip39'), 0, 'maza')]})});
                diag.fetchStatus = resp.status;
                diag.fetchBody = (await resp.text()).slice(0, 220);
                diag.refreshResult = await refreshState('manual', 'maza');
              } catch (e) { diag.diagError = String(e); }
              return {
                diag: diag,
                coin: stateCoin,
                status: walletState.status,
                height: walletState.snapshot ? walletState.snapshot.height : null,
                balanceSats: walletState.snapshot ? walletState.snapshot.balanceSats : null,
                addresses: walletState.snapshot ? walletState.snapshot.addresses.length : 0,
                shown: document.body.innerText.match(/\\d+\\.\\d{4}/g),
                error: walletState.error ? String(walletState.error) : null
              };
            }""")
            page.wait_for_timeout(1200)
            page.screenshot(path=os.path.join(work, "maza-ui-e2e.png"))
            print("screenshot:", os.path.join(work, "maza-ui-e2e.png"))
            browser.close()

        print(json.dumps({"result": result, "pageErrors": errors[:5]}, indent=1))
        ok = (result.get("balanceSats") == 6999700000 and result.get("height") == fixture.TIP_HEIGHT
              and not errors)
        print("\nE2E UI: " + ("PASS — wallet shows %.4f MAZA from the chain" %
                              ((result.get("balanceSats") or 0) / 1e8) if ok else "FAIL"))
        return 0 if ok else 1
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        node.shutdown()


if __name__ == "__main__":
    sys.exit(main())
