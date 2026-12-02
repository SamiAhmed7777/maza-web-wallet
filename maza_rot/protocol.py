"""Wire protocol: request parsing, response construction, CCP1 wrapping.

The contract is the one CC-WALLET's proxy enforces (read from proxy.php's own
validators, not from documentation):

  <id>|status|<coin>[,<height>...]
  <id>|pubs|<addr,addr,...>                      full snapshot
  <id>|pubs|<height>;<addr,...>;<marker,...>    delta snapshot
  <id>|history|<addr,...>
  <id>|send|<rawtx hex>
  <id>|txstatus|<txid>
  <id>|zeroconf|<txid>,<address>,<amountSats>

Responses are single-line JSON objects. When a registration exists for the
calling proxy, every request arrives wrapped as

  CCP1|<proxyId>|<rotId>|<timestamp>|<mac>|<body>

and every response must be wrapped the same way with the response MAC.
"""

import hashlib
import hmac
import json
import time

COMMANDS = ("status", "pubs", "history", "send", "txstatus", "zeroconf")


class ProtocolError(Exception):
    def __init__(self, code, request_id=None):
        Exception.__init__(self, code)
        self.code = code
        self.request_id = request_id


def is_hex64(value):
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def is_request_id(value):
    """The proxy mints request ids as bin2hex(random_bytes(16)) — 32 hex chars."""
    if not isinstance(value, str) or len(value) != 32:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def parse_line(line, max_bytes):
    """Split a plain (unwrapped) request line into (id, command, params)."""
    if len(line.encode("utf-8")) > max_bytes:
        raise ProtocolError("REQUEST_TOO_LARGE")
    parts = line.split("|", 2)
    if len(parts) != 3:
        raise ProtocolError("MALFORMED_REQUEST")
    request_id, command, params = parts
    if not is_request_id(request_id):
        raise ProtocolError("INVALID_REQUEST_ID")
    if command not in COMMANDS:
        raise ProtocolError("UNKNOWN_COMMAND", request_id)
    return request_id, command, params


def parse_pubs(params, max_addresses):
    """Returns (addresses, delta) where delta is None or {height, changes}."""
    if ";" in params:
        fields = params.split(";")
        if len(fields) != 3:
            raise ProtocolError("MALFORMED_PUBS")
        height_text, addresses_text, markers_text = fields
        if not height_text.isdigit():
            raise ProtocolError("MALFORMED_PUBS")
        addresses = _split_addresses(addresses_text, max_addresses)
        markers = markers_text.split(",") if markers_text else []
        if len(markers) != len(addresses):
            raise ProtocolError("MALFORMED_PUBS")
        changes = []
        for marker in markers:
            if marker == "-" or marker == "":
                changes.append(None)
            elif marker.isdigit():
                changes.append(int(marker))
            else:
                raise ProtocolError("MALFORMED_PUBS")
        return addresses, {"height": int(height_text), "changes": changes}
    return _split_addresses(params, max_addresses), None


def _split_addresses(text, max_addresses):
    addresses = [a for a in text.split(",") if a]
    if not addresses:
        raise ProtocolError("NO_ADDRESSES")
    if len(addresses) > max_addresses:
        raise ProtocolError("TOO_MANY_ADDRESSES")
    if len(set(addresses)) != len(addresses):
        raise ProtocolError("DUPLICATE_ADDRESS")
    return addresses


def dumps(body):
    return json.dumps(body, separators=(",", ":"), ensure_ascii=True)


# ---------------------------------------------------------------- CCP1 wrapper


def unwrap_request(raw, tokens):
    """Verify and unwrap a CCP1 request.

    `tokens` maps proxyId -> authToken. Returns (proxyId, body). Raises
    ProtocolError when the frame or MAC is wrong.
    """
    parts = raw.split("|", 5)
    if len(parts) != 6 or parts[0] != "CCP1":
        raise ProtocolError("MALFORMED_FRAME")
    proxy_id, rot_id, timestamp_text, mac, body = parts[1], parts[2], parts[3], parts[4], parts[5]
    token = tokens.get(proxy_id)
    if not token:
        raise ProtocolError("UNKNOWN_PROXY")
    if not timestamp_text.lstrip("-").isdigit():
        raise ProtocolError("MALFORMED_FRAME")
    if abs(time.time() - int(timestamp_text)) > 120:
        raise ProtocolError("STALE_FRAME")
    expected = hmac.new(
        token.encode("utf-8"),
        ("CCP1|REQ|%s|%s|%s|%s" % (proxy_id, rot_id, timestamp_text, body)).encode("utf-8"),
        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, mac):
        raise ProtocolError("BAD_REQUEST_MAC")
    return proxy_id, body


def wrap_response(proxy_id, rot_id, token, body_text):
    timestamp = str(int(time.time()))
    mac = hmac.new(
        token.encode("utf-8"),
        ("CCP1|RES|%s|%s|%s|%s" % (proxy_id, rot_id, timestamp, body_text)).encode("utf-8"),
        hashlib.sha256).hexdigest()
    return "CCP1|%s|%s|%s|%s|%s" % (proxy_id, rot_id, timestamp, mac, body_text)
