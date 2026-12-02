#!/usr/bin/env python3
"""HTTPS static server for local UI checks (the wallet force-upgrades http->https).

Serves the wallet tree over TLS with a self-signed certificate and answers
/proxy.php through `php-cgi` when available, so the page behaves exactly as it
would behind Caddy.

Usage: python3 tools/https_dev_server.py <docroot> <port> <cert> <key>
"""

import http.server
import os
import ssl
import subprocess
import sys

DOCROOT = sys.argv[1]
PORT = int(sys.argv[2])
CERT = sys.argv[3]
KEY = sys.argv[4]
BACKEND = sys.argv[5] if len(sys.argv) > 5 else ""


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DOCROOT, **kwargs)

    def do_POST(self):
        if not self.path.startswith("/proxy.php"):
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if BACKEND:
            # Forward to a real PHP server (php -S) — the exact proxy the
            # wallet will talk to in production, just behind TLS here.
            import urllib.error
            import urllib.request
            request = urllib.request.Request(BACKEND + "/proxy.php", data=body, method="POST",
                                             headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    payload = response.read()
                    status = response.status
                    content_type = response.headers.get("Content-Type", "application/json")
            except urllib.error.HTTPError as error:
                payload = error.read()
                status = error.code
                content_type = "application/json"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        env = dict(os.environ)
        env.update({
            "REQUEST_METHOD": "POST",
            "CONTENT_TYPE": self.headers.get("Content-Type", "application/json"),
            "CONTENT_LENGTH": str(len(body)),
            "SCRIPT_FILENAME": os.path.join(DOCROOT, "proxy.php"),
            "SCRIPT_NAME": "/proxy.php",
            "SERVER_NAME": "127.0.0.1",
            "SERVER_PORT": str(PORT),
            "SERVER_PROTOCOL": "HTTP/1.1",
            "REMOTE_ADDR": self.client_address[0],
            "HTTPS": "on",
        })
        try:
            completed = subprocess.run(["php-cgi"], input=body, env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            self.send_error(500)
            return
        raw = completed.stdout
        head, _, payload = raw.partition(b"\r\n\r\n")
        status = 200
        headers = []
        for line in head.decode("latin-1").split("\r\n"):
            if line.lower().startswith("status:"):
                status = int(line.split()[1])
            elif ":" in line:
                headers.append(line)
        self.send_response(status)
        for header in headers:
            name, _, value = header.partition(":")
            self.send_header(name.strip(), value.strip())
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(CERT, KEY)
server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
server.socket = context.wrap_socket(server.socket, server_side=True)
print("serving %s on https://127.0.0.1:%d" % (DOCROOT, PORT), flush=True)
server.serve_forever()
