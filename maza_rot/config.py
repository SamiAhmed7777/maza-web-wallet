"""Configuration for the MAZA ROT.

Everything comes from the environment (systemd EnvironmentFile) so the same
code runs unchanged on a developer box and on Maza-owned hosting. Nothing
secret is ever printed: RPC credentials and registration tokens stay in
memory or in a 0600 state file.
"""

import hashlib
import os
import re
import socket


class ConfigError(Exception):
    pass


def _int(name, default, minimum=None, maximum=None):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        value = default
    else:
        try:
            value = int(raw, 10)
        except ValueError:
            raise ConfigError("%s must be an integer" % name)
    if minimum is not None and value < minimum:
        raise ConfigError("%s must be >= %d" % (name, minimum))
    if maximum is not None and value > maximum:
        raise ConfigError("%s must be <= %d" % (name, maximum))
    return value


def _hostport(name, default):
    raw = os.environ.get(name, default)
    host, _, port = raw.rpartition(":")
    if not host or not port.isdigit():
        raise ConfigError("%s must be host:port" % name)
    return host, int(port, 10)


class Config(object):
    def __init__(self):
        self.bind_host, self.bind_port = _hostport("MAZA_ROT_BIND", "127.0.0.1:18721")
        self.indexer_db = os.environ.get("MAZA_ROT_INDEXER_DB", "")
        self.node_conf = os.environ.get("MAZA_ROT_NODE_CONF", "")
        self.rpc_url = os.environ.get("MAZA_ROT_RPC_URL", "")
        self.rpc_user = os.environ.get("MAZA_ROT_RPC_USER", "")
        self.rpc_password = os.environ.get("MAZA_ROT_RPC_PASSWORD", "")
        # The proxy accepts a rotId of exactly 32 lowercase hex chars, a
        # nickname of [A-Za-z0-9._-]{1,32} and a version of
        # [A-Za-z0-9][A-Za-z0-9._+-]{0,31} (proxy.php safeRotId/safeNickname/
        # safeRotVersion). Defaults are derived to satisfy all three.
        configured_id = os.environ.get("MAZA_ROT_ID", "")
        if configured_id and not re.fullmatch(r"[0-9a-f]{32}", configured_id):
            raise ConfigError("MAZA_ROT_ID must be exactly 32 lowercase hex characters")
        self.rot_id = configured_id or hashlib.sha256(
            ("maza-rot:" + socket.gethostname()).encode("utf-8")).hexdigest()[:32]
        nickname = os.environ.get("MAZA_ROT_NICKNAME") or re.sub(
            r"[^A-Za-z0-9._-]", "-", socket.gethostname())[:32] or "maza-rot"
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", nickname):
            raise ConfigError("MAZA_ROT_NICKNAME must match [A-Za-z0-9._-]{1,32}")
        self.nickname = nickname
        version = os.environ.get("MAZA_ROT_VERSION", "maza-rot-0.1.0")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}", version):
            raise ConfigError("MAZA_ROT_VERSION must match [A-Za-z0-9][A-Za-z0-9._+-]{0,31}")
        self.version = version
        self.coin = "MAZA"
        self.max_addresses = _int("MAZA_ROT_MAX_ADDRESSES", 51, 1, 512)
        self.max_request_bytes = _int("MAZA_ROT_MAX_REQUEST_BYTES", 65536, 1024, 1048576)
        self.request_timeout = _int("MAZA_ROT_REQUEST_TIMEOUT", 20, 1, 300)
        self.max_history_events = _int("MAZA_ROT_MAX_HISTORY_EVENTS", 2000, 1, 2000)
        self.checkpoint_count = _int("MAZA_ROT_CHECKPOINTS", 8, 1, 8)
        self.checkpoint_spacing = _int("MAZA_ROT_CHECKPOINT_SPACING", 10000, 1, 10000000)
        self.state_file = os.environ.get("MAZA_ROT_STATE_FILE", "")
        self.proxy_url = os.environ.get("MAZA_ROT_PROXY_URL", "")
        if self.proxy_url:
            allow_http = os.environ.get("MAZA_ROT_ALLOW_HTTP_PROXY", "0") == "1"
            if not self.proxy_url.startswith("https://") and not allow_http:
                raise ConfigError("MAZA_ROT_PROXY_URL must use https (set "
                                  "MAZA_ROT_ALLOW_HTTP_PROXY=1 only for local tests)")
        self.registration_port = _int("MAZA_ROT_PUBLIC_PORT", self.bind_port, 1, 65535)
        self.heartbeat_interval = _int("MAZA_ROT_HEARTBEAT_INTERVAL", 60, 10, 3600)
        self.accept_plaintext = os.environ.get("MAZA_ROT_ACCEPT_PLAINTEXT", "1") == "1"
        self.ready_max_lag = _int("MAZA_ROT_READY_MAX_LAG", 12, 0, 10000)
        self.log_level = os.environ.get("MAZA_ROT_LOG_LEVEL", "info").lower()

        if not self.indexer_db:
            raise ConfigError("MAZA_ROT_INDEXER_DB is required")
        if not (self.node_conf or self.rpc_url):
            raise ConfigError("set MAZA_ROT_NODE_CONF or MAZA_ROT_RPC_URL")
        if self.proxy_url and not self.state_file:
            raise ConfigError("MAZA_ROT_STATE_FILE is required for registration")
