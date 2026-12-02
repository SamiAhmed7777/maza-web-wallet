"""Base58Check, hash160 and P2PKH script helpers (stdlib only).

MAZA mainnet: PUBKEY_ADDRESS 50, SCRIPT_ADDRESS 9 (MazaCore v0.16.3
chainparams.cpp:171-173). The ROT serves legacy P2PKH only — the same
compatibility boundary the upstream ROT declares — so an address is fully
described by its version byte and 20-byte hash, and its scriptPubKey can be
rebuilt exactly from the address itself.
"""

import hashlib

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
MAZA_PUBKEY_VERSION = 50


def sha256(b):
    return hashlib.sha256(b).digest()


def hash160(b):
    return hashlib.new("ripemd160", sha256(b)).digest()


def b58decode_check(text):
    """Decode Base58Check. Returns (version, payload) or raises ValueError."""
    if not isinstance(text, str) or not (26 <= len(text) <= 50):
        raise ValueError("bad base58 length")
    n = 0
    for char in text:
        pos = B58.find(char)
        if pos < 0:
            raise ValueError("bad base58 character")
        n = n * 58 + pos
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    pad = 0
    for char in text:
        if char != "1":
            break
        pad += 1
    raw = b"\x00" * pad + raw
    if len(raw) < 5:
        raise ValueError("short base58 payload")
    body, checksum = raw[:-4], raw[-4:]
    if sha256(sha256(body))[:4] != checksum:
        raise ValueError("bad base58 checksum")
    return body[0], body[1:]


def b58encode_check(version, payload):
    raw = bytes([version]) + payload
    raw += sha256(sha256(raw))[:4]
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    for byte in raw:
        if byte:
            break
        out = "1" + out
    return out


def p2pkh_script(address, version=MAZA_PUBKEY_VERSION):
    """The 25-byte P2PKH scriptPubKey hex for a MAZA address.

    Raises ValueError when the address is not a valid mainnet P2PKH address,
    which is exactly the set this ROT is allowed to answer for.
    """
    addr_version, payload = b58decode_check(address)
    if addr_version != version:
        raise ValueError("wrong address version")
    if len(payload) != 20:
        raise ValueError("bad payload length")
    return "76a914" + payload.hex() + "88ac"


def is_p2pkh_address(address, version=MAZA_PUBKEY_VERSION):
    try:
        p2pkh_script(address, version)
        return True
    except ValueError:
        return False
