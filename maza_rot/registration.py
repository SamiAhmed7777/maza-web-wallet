"""Protocol-1 registration and heartbeat (how a ROT joins a proxy).

Registration flow, as implemented by the proxy's own handlers:

  1. POST {"operation":"rotRegister","protocol":1,"coin","rotId","nickname",
           "rotVersion","port"}  ->  201 {authToken, proxyId, expiresIn, ...}
  2. POST {"operation":"rotRegistrationStatus","coin","rotId","timestamp",
           "ackSequence","mac"} every `heartbeat_interval` seconds, where
           mac = HMAC-SHA256(authToken, "CCP1|REGISTRATION|proxyId|rotId|coin|timestamp|ackSequence")
  3. The proxy answers with a signed body (mac over a fixed field list) and,
     when it wants to, probe the ROT directly over TCP.

Statuses: CANDIDATE (registered, not yet trusted) -> READY/LEADING once the
proxy's checkpoint vote accepts us. The central operator flips a proxy to OK;
nothing here can force that.
"""

import hashlib
import hmac
import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger("maza_rot.registration")


class Registration(object):
    def __init__(self, config, tokens, state_path=None):
        self.config = config
        self.tokens = tokens
        self.state_path = state_path or config.state_file
        self.proxy_id = None
        self.rot_id = config.rot_id
        self.auth_token = None
        self.ack_sequence = 0
        self.clock_offset = 0.0
        self.status = "UNREGISTERED"
        self.verified_responses = 0
        self.rejected_responses = 0
        self._load()

    # ------------------------------------------------------------ state file

    def _load(self):
        if not self.state_path or not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            log.warning("registration state unreadable; will re-register")
            return
        self.proxy_id = data.get("proxyId")
        self.rot_id = data.get("rotId") or self.rot_id
        self.auth_token = data.get("authToken")
        self.ack_sequence = int(data.get("ackSequence") or 0)
        if self.proxy_id and self.auth_token:
            self.tokens[self.proxy_id] = self.auth_token
            self.status = "REGISTERED"

    def _save(self):
        if not self.state_path:
            return
        parent = os.path.dirname(self.state_path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        payload = {"proxyId": self.proxy_id, "rotId": self.rot_id,
                   "authToken": self.auth_token, "ackSequence": self.ack_sequence}
        tmp = self.state_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(payload).encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------ transport

    def _post(self, body):
        payload = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.config.proxy_url, data=payload, method="POST")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read().decode("utf-8"))
            except ValueError:
                return error.code, {}

    # ------------------------------------------------------------ operations

    def register(self):
        if not self.config.proxy_url:
            return False
        body = {"operation": "rotRegister", "protocol": 1,
                "coin": self.config.coin, "rotId": self.rot_id,
                "nickname": self.config.nickname,
                "rotVersion": self.config.version,
                "port": self.config.registration_port}
        try:
            status, data = self._post(body)
        except Exception as error:
            log.warning("registration request failed: %s", error.__class__.__name__)
            return False
        if status not in (200, 201) or not data.get("ok"):
            log.warning("registration refused: %s", data.get("error", status))
            return False
        self.proxy_id = data.get("proxyId")
        self.auth_token = data.get("authToken")
        self.ack_sequence = 0
        if not self.proxy_id or not self.auth_token:
            log.warning("registration answer missing credentials")
            return False
        self.tokens[self.proxy_id] = self.auth_token
        self.status = data.get("status", "CANDIDATE")
        self._save()
        log.info("registered with proxy %s (status %s)", self.proxy_id, self.status)
        return True

    def mac(self, timestamp):
        message = "CCP1|REGISTRATION|%s|%s|%s|%s|%s" % (
            self.proxy_id, self.rot_id, self.config.coin, timestamp, self.ack_sequence)
        return hmac.new(self.auth_token.encode("utf-8"), message.encode("utf-8"),
                        hashlib.sha256).hexdigest()

    @staticmethod
    def messages_digest(messages):
        """The proxy's own digest: sha256(json_encode(array_values(messages)))."""
        encoded = json.dumps(messages, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def response_mac(self, data):
        """Recompute the proxy's response MAC over the fields it signs.

        proxy.php builds:
          CCP1|REGISTRATION-RES|<proxyId>|<rotId>|<coin>|<ts>|<ok>|<status>|
          <error>|<nickname>|<expiresIn>|<retryAfter>|<latency>|<sequence>|
          <messagesDigest>|<serverTime>
        with ok as '1'/'0' and absent optional fields as empty strings.
        """
        def text(value):
            return "" if value is None else str(value)

        message = "|".join([
            "CCP1", "REGISTRATION-RES", text(data.get("proxyId", self.proxy_id)),
            text(data.get("rotId", self.rot_id)), text(data.get("coin", self.config.coin)),
            text(data.get("timestamp")), "1" if data.get("ok") else "0",
            text(data.get("status")), text(data.get("error")), text(data.get("nickname")),
            text(data.get("expiresIn")), text(data.get("retryAfter")),
            text(data.get("statusLatencyMs")), text(data.get("messageSequence")),
            self.messages_digest(data.get("messages") or []), text(data.get("serverTime")),
        ])
        return hmac.new(self.auth_token.encode("utf-8"), message.encode("utf-8"),
                        hashlib.sha256).hexdigest()

    def verify_response(self, data):
        """True only when the body carries the proxy's MAC over its own fields."""
        if not isinstance(data, dict) or not isinstance(data.get("mac"), str):
            return False
        return hmac.compare_digest(self.response_mac(data), data["mac"])

    def heartbeat(self):
        """One status exchange. Returns True when the exchange completed.

        Trust rules, in order:
          * a body carrying `mac` must verify, or nothing in it is used;
          * a body carrying status/messages WITHOUT a mac is ignored entirely;
          * unsigned answers never change status, the acknowledgement cursor
            or the clock offset. The one unsigned exception is a
            REGISTRATION_NOT_FOUND refusal, which only triggers a fresh
            registration attempt: that attempt takes effect solely if the
            proxy issues a new token over the configured HTTPS transport, so
            a forged 404 can at worst cause a redundant re-registration.
        """
        if not (self.proxy_id and self.auth_token):
            return False
        timestamp = int(time.time() + self.clock_offset)
        body = {"operation": "rotRegistrationStatus", "coin": self.config.coin,
                "rotId": self.rot_id, "timestamp": timestamp,
                "ackSequence": self.ack_sequence, "mac": self.mac(timestamp)}
        try:
            status, data = self._post(body)
        except Exception as error:
            log.warning("heartbeat failed: %s", error.__class__.__name__)
            return False
        if not isinstance(data, dict):
            log.warning("heartbeat answer was not an object; ignoring")
            return False

        signed = "mac" in data
        if signed and not self.verify_response(data):
            self.rejected_responses += 1
            log.warning("heartbeat response failed MAC verification; ignoring it")
            return False
        if signed:
            self.verified_responses += 1
        elif "status" in data or "messages" in data:
            self.rejected_responses += 1
            log.warning("unsigned status answer ignored")
            return False

        if status == 404 and data.get("error") == "REGISTRATION_NOT_FOUND":
            # The proxy forgot us (its 404 is unsigned by design). Nothing in
            # this body is trusted: no status change, no token clearing — just
            # a registration attempt that only takes effect if the proxy hands
            # out a new token over the configured HTTPS transport.
            log.warning("registration not found; attempting a fresh registration")
            return self.register()
        if status == 400 and data.get("error") == "INVALID_MESSAGE_ACK":
            if not signed:
                log.warning("unsigned INVALID_MESSAGE_ACK ignored (ack cursor kept)")
                return False
        if status == 409 and data.get("error") == "CLOCK_SKEW":
            if not signed or not data.get("serverTime"):
                log.warning("unsigned or incomplete CLOCK_SKEW ignored")
                return False
            self.clock_offset = float(data["serverTime"]) - time.time()
            log.info("clock offset adjusted to %.1fs", self.clock_offset)
            return True
        if status != 200 or not data.get("ok"):
            log.warning("heartbeat refused: %s", data.get("error", status))
            return False
        self.status = data.get("status", self.status)
        messages = data.get("messages") or []
        if messages:
            for message in messages:
                log.info("proxy message %s: %s", message.get("code"), message.get("text"))
            sequence = data.get("messageSequence")
            if isinstance(sequence, int) and sequence > self.ack_sequence:
                self.ack_sequence = sequence
                self._save()
        return True
