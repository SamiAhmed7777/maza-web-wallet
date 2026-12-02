"""MAZA ROT entry point.

  python3 -m maza_rot                  serve (default)
  python3 -m maza_rot serve            serve
  python3 -m maza_rot status           print a status answer for this ROT
  python3 -m maza_rot selftest         run the offline test suite

Environment (see maza_rot/config.py) drives everything; nothing is written
outside MAZA_ROT_STATE_FILE.
"""

import argparse
import logging
import signal
import sys
import threading

from . import config as config_module
from .node import NodeClient
from .registration import Registration
from .service import RotServer, Service
from .store import RotStore


def build(require_node=True):
    config = config_module.Config()
    store = RotStore(config.indexer_db)
    node = None
    if require_node:
        node = NodeClient(conf_path=config.node_conf, url=config.rpc_url,
                          user=config.rpc_user, password=config.rpc_password)
    return config, store, node


def cmd_serve(args):
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log = logging.getLogger("maza_rot")
    config, store, node = build()
    service = Service(config, store, node)
    registration = Registration(config, service.tokens)
    if registration.status == "UNREGISTERED" and config.proxy_url:
        registration.register()

    stop = threading.Event()

    def heartbeat_loop():
        while not stop.is_set():
            try:
                registration.heartbeat()
            except Exception:
                log.warning("heartbeat loop error")
            stop.wait(config.heartbeat_interval)

    threading.Thread(target=heartbeat_loop, name="rot-heartbeat", daemon=True).start()

    server = RotServer((config.bind_host, config.bind_port), service)
    log.info("maza-rot listening on %s:%d as %s", config.bind_host,
             config.bind_port, config.rot_id)

    def shutdown(signum, frame):
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop.set()
        server.server_close()
    return 0


def cmd_status(args):
    config, store, node = build(require_node=False)
    service = Service(config, store, node)
    print(service.handle_body("0" * 32 + "|status|" + config.coin))
    return 0


def cmd_selftest(args):
    import unittest
    loader = unittest.TestLoader()
    suite = loader.discover("tests", pattern="test_maza_rot*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="maza_rot")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve")
    sub.add_parser("status")
    sub.add_parser("selftest")
    args = parser.parse_args(argv)
    command = args.command or "serve"
    if command == "serve":
        return cmd_serve(args)
    if command == "status":
        return cmd_status(args)
    if command == "selftest":
        return cmd_selftest(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
