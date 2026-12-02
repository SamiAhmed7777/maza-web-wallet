#!/usr/bin/env python3
"""Independent MAZA derivation oracle (implementation #2), stdlib only.

Purpose: cross-check the browser wallet's BIP39/BIP32/BIP44 output against a
second, independent implementation before any address or vector is pinned in
the MAZA coin specification. The browser stack (jsbip39 + bitcoinjs 3.3.2 POS)
is implementation #1; this file is implementation #2 and shares no code with it.

Anchors (all fetched, never recalled):
  - BIP39 seed vector for "abandon ... about" (Trezor vectors.json).
  - MAZA network parameters: PUBKEY_ADDRESS 50, SCRIPT_ADDRESS 9, WIF 224,
    BIP44 coin type 13 (maza-mobile-wallet/DECISIONS.md D18, fetched from
    MazaCore v0.16.3 chainparams.cpp:171-177).

Usage:
  python3 tools/maza_oracle.py
prints the pinned vectors as JSON; exit 0 when the internal anchors pass.
"""

import hashlib
import hmac
import json
import sys

# ---------------------------------------------------------------- primitives

P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8

MAZA_PUBKEY_VERSION = 50      # chainparams.cpp:171
MAZA_BIP44_COIN = 13          # DECISIONS.md D18


def sha256(b):
    return hashlib.sha256(b).digest()


def hash160(b):
    return hashlib.new("ripemd160", sha256(b)).digest()


def hmac512(key, data):
    return hmac.new(key, data, hashlib.sha512).digest()


B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def base58check(version, payload):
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


def point_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    if p1[0] == p2[0] and (p1[1] + p2[1]) % P == 0:
        return None
    if p1 == p2:
        lam = (3 * p1[0] * p1[0] * pow(2 * p1[1], P - 2, P)) % P
    else:
        lam = ((p2[1] - p1[1]) * pow(p2[0] - p1[0], P - 2, P)) % P
    x = (lam * lam - p1[0] - p2[0]) % P
    return (x, (lam * (p1[0] - x) - p1[1]) % P)


def point_mul(k, point=(GX, GY)):
    result = None
    addend = point
    while k:
        if k & 1:
            result = point_add(result, addend)
        addend = point_add(addend, addend)
        k >>= 1
    return result


def compressed_pubkey(priv_int):
    x, y = point_mul(priv_int)
    return bytes([2 + (y & 1)]) + x.to_bytes(32, "big")


def address_for_privkey(priv_int, version=MAZA_PUBKEY_VERSION):
    return base58check(version, hash160(compressed_pubkey(priv_int)))


# ---------------------------------------------------------------- BIP39/BIP32


def bip39_seed(mnemonic, passphrase=""):
    return hashlib.pbkdf2_hmac(
        "sha512", mnemonic.encode("utf-8"), ("mnemonic" + passphrase).encode("utf-8"), 2048
    )


def master_key(seed):
    i = hmac512(b"Bitcoin seed", seed)
    return int.from_bytes(i[:32], "big"), i[32:]


def ckd_priv(k, c, index):
    if index >= 0x80000000:
        data = b"\x00" + k.to_bytes(32, "big") + index.to_bytes(4, "big")
    else:
        data = compressed_pubkey(k) + index.to_bytes(4, "big")
    i = hmac512(c, data)
    child = (int.from_bytes(i[:32], "big") + k) % N
    if child == 0:
        raise ValueError("invalid child key")
    return child, i[32:]


def derive_path(seed, path):
    k, c = master_key(seed)
    for part in path.replace("m/", "").split("/"):
        hardened = part.endswith("'")
        index = int(part.rstrip("'")) + (0x80000000 if hardened else 0)
        k, c = ckd_priv(k, c, index)
    return k, c


# ---------------------------------------------------------------- vectors

MNEMONIC = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
PASSPHRASE = "TREZOR"
EXPECTED_SEED = (
    "5eb00bbddcf069084889a8ab9155568165f5c453ccb85e70811aaed6f6da5fc1"
    "9a5ac40b389cd370d086206dec8aa6c43daea6690f20ad3d8d48b2d2ce9e38e4"
)
# Cross-check values produced by the browser stack (jsbip39 + bitcoinjs 3.3.2
# POS fork, network "maza") — implementation #1. Agreement between the two
# implementations is what pins them.
EXPECTED_ADDRESSES = {
    0: "MLhJ8cs5sG8YY6YcMs5rmqCV6hZjqF7LEE",
    1: "M8jVzPpyy3HMLfhahY2fnqquLfqENRXaW8",
    10: "MJgVh8XPxFYKcZCd9ePnkk9Se4PCXBoNy1",
}
EXPECTED_PASSPHRASE_ADDRESS = "MMgZuLyKwC8i5F57D2x4KtE9fTzGD8XhvH"


def main():
    failures = []
    seed = bip39_seed(MNEMONIC, "")
    if seed.hex() != EXPECTED_SEED:
        failures.append("BIP39 seed vector mismatch")

    addresses = {}
    for index in (0, 1, 10):
        k, _ = derive_path(seed, "m/44'/%d'/0'/0/%d" % (MAZA_BIP44_COIN, index))
        addresses[index] = address_for_privkey(k)
        if addresses[index] != EXPECTED_ADDRESSES[index]:
            failures.append("address mismatch at index %d" % index)

    seed_p = bip39_seed(MNEMONIC, PASSPHRASE)
    k_p, _ = derive_path(seed_p, "m/44'/%d'/0'/0/0" % MAZA_BIP44_COIN)
    passphrase_address = address_for_privkey(k_p)
    if passphrase_address != EXPECTED_PASSPHRASE_ADDRESS:
        failures.append("passphrase address mismatch")

    k0, _ = derive_path(seed, "m/44'/%d'/0'/0/0" % MAZA_BIP44_COIN)
    print(json.dumps({
        "mnemonic": MNEMONIC,
        "seed": seed.hex(),
        "addresses": {str(k): v for k, v in addresses.items()},
        "passphrase": PASSPHRASE,
        "passphraseAddress": passphrase_address,
        "pubkey0": compressed_pubkey(k0).hex(),
        "checks": "PASS" if not failures else "FAIL",
        "failures": failures,
    }, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
