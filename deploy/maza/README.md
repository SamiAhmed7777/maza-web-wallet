# MAZA ROT deployment kit

The ROT is the third CC-WALLET layer: a per-coin observer beside the coin
Core. This kit runs it on a host that already runs:

* the MAZA node (`mazad`), with its `maza.conf`,
* the MAZA lean indexer (`maza_indexer`), with its sqlite database.

Both already exist on the current host. The ROT adds no chain data of its own:
it reads the indexer database read-only and uses the node only for broadcast,
mempool and height.

## 1. Accounts and permissions

The ROT must be able to read the indexer database (and its `-wal`/`-shm`
files) but must never write to it:

```sh
useradd --system --home /var/lib/maza-rot --shell /usr/sbin/nologin maza-rot
install -d -m 0750 -o maza-rot -g maza-rot /var/lib/maza-rot
usermod -a -G maza-indexer maza-rot
```

## 2. Install the code

```sh
install -d /opt/maza-rot/current
rsync -a --exclude tests --exclude .git ./maza_rot/ /opt/maza-rot/current/maza_rot/
```

## 3. Environment file

`/etc/maza-rot.env` (mode 0640, owner root:maza-rot):

```
MAZA_ROT_BIND=127.0.0.1:18721
MAZA_ROT_PUBLIC_PORT=18721
MAZA_ROT_INDEXER_DB=/var/lib/maza-indexer/maza_indexer.db
MAZA_ROT_NODE_CONF=/etc/maza/maza.conf
# The proxy accepts only: rotId = exactly 32 lowercase hex chars,
# nickname = [A-Za-z0-9._-]{1,32}, version = [A-Za-z0-9][A-Za-z0-9._+-]{0,31}.
# Omit MAZA_ROT_ID and the ROT derives a stable 32-hex id from the hostname;
# omitting the nickname uses the sanitised hostname. Values below are examples.
MAZA_ROT_ID=3f9c2a7b5e1d4086a2c9b7d4e6f80125
MAZA_ROT_NICKNAME=maza-rot-1
MAZA_ROT_STATE_FILE=/var/lib/maza-rot/registration.json
# Set these two to join a proxy's registry (protocol 1). Leave unset to run
# as a pinned legacy ROT behind your own proxy. HTTPS is required (the proxy
# refuses plain-HTTP registration); MAZA_ROT_ALLOW_HTTP_PROXY=1 exists only
# for local test harnesses.
#MAZA_ROT_PROXY_URL=https://wallet.example.org/proxy.php
#MAZA_ROT_HEARTBEAT_INTERVAL=60
```

## 4. systemd unit

`/etc/systemd/system/maza-rot.service`:

```ini
[Unit]
Description=MAZA ROT (CC-WALLET observer)
After=network-online.target maza-indexer.service
Wants=network-online.target

[Service]
Type=simple
User=maza-rot
Group=maza-rot
EnvironmentFile=/etc/maza-rot.env
WorkingDirectory=/opt/maza-rot/current
ExecStart=/usr/bin/python3 -m maza_rot serve
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadOnlyPaths=/var/lib/maza-indexer
ReadWritePaths=/var/lib/maza-rot

[Install]
WantedBy=multi-user.target
```

```sh
systemctl daemon-reload
systemctl enable --now maza-rot
journalctl -u maza-rot -n 20 --no-pager
```

## 5. Point the proxy at it

Two ways, and they are not interchangeable:

* **Pinned legacy ROT (protocol 0)** — for a proxy you operate. Add to the
  proxy's `operator-config.json`:

  ```json
  {
    "schemaVersion": 1,
    "bootstrapUrl": "https://wallet.communitycoins.org/proxy.php",
    "acceptedCoins": ["MAZA"],
    "primaryCoin": "MAZA",
    "pinnedLegacyRots": {
      "MAZA": [
        {"host": "127.0.0.1", "port": 18721, "observerPriority": 1}
      ]
    }
  }
  ```

* **Protocol-1 registration** — for joining a proxy you do not operate (the
  communitycoins.org directory). Set `MAZA_ROT_PROXY_URL` and
  `MAZA_ROT_STATE_FILE`; the ROT registers, receives an `authToken`, and then
  heartbeats. The proxy reports it as `CANDIDATE`; the central operator
  decides when it becomes `OK`. Nothing on this side can force that.

## 6. Verify

```sh
# the ROT answers status on its own socket
printf '%s|status|MAZA\n' "$(printf 'ab%.0s' $(seq 16))" | timeout 5 nc 127.0.0.1 18721

# the proxy accepts the ROT's answers for a real address
curl -s -X POST https://<wallet-host>/proxy.php \
  -H 'Content-Type: application/json' \
  -d '{"operation":"state","coin":"MAZA","addresses":["<address>"]}'
```

A `200` with `ok:true`, a `height` matching the node, and `balance` equal to
the UTXO sum is the pass condition. The proxy validates every field itself, so
a malformed answer is rejected with `MAZA_STATE_UNAVAILABLE` rather than shown.
