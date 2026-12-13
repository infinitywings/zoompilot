# Sonata IP link, version 1

The optional bridge provides status and a temporary hold on managed offroad uploads. It has no path for publishing cereal messages, changing driving settings, invoking arbitrary commands or switching the hotspot. The JetLink USB interface, inference protocol and safety processes are unchanged. Testing so far uses loopback and synthetic inputs.

## Device configuration

All names below are relative to the private, owner-only directory `/data/comma-backup`. Keep these files outside the repository. An installation must supply its own pair of identities. Nothing in this branch creates an identity, changes the network, or enables the bridge on installation.

| File | Purpose |
| --- | --- |
| `bridge/bind` | One local IPv4 address on the intended network. The listener uses TCP 43871. The allowed ranges are RFC 1918, loopback, link-local and shared 100.64/10. Wildcards and public addresses are rejected. |
| `bridge/identity.pem`, `bridge/identity.key` | Server certificate for DNS name `sonata-comma` with serverAuth and matching mode 0600 key. |
| `bridge/ca.pem` | Dedicated pair CA. Its only client certificate belongs to the Mac and has clientAuth. |
| `bridge.enabled` | Explicit manager opt-in, independent of the backup and hotspot UI. Remove this marker to stop the service. Restart the service after identity or bind changes. |
| `bridge/allow-location` | Optional permission for the separate location request. Omit by default. |
| `bridge/allow-backup` | Optional permission to request or release a short offroad upload pause. Omit by default. |

A missing address or incomplete identity leaves the worker idle. It retries initialization every ten seconds. The service requires Python TLS 1.3 and mutual certificate verification. See [Python SSL contexts](https://docs.python.org/3.12/library/ssl.html#ssl.CERT_REQUIRED). Use a dedicated CA per pair and replace both identities if either key is lost. Keep the target clock correct for certificate validity.

## Protocol

Every line is one UTF-8 JSON object plus LF. The server sends `{"v":1,"id":0,"next":"<challenge>"}` after the TLS handshake. Each request has exactly four fields, for example `{"v":1,"id":1,"op":"status","token":"<challenge>"}`. The integer ID increments by one within a connection. Each response echoes the ID and supplies a new challenge, plus either `ok=true` and `data` or `ok=false` and `error`. Denials return no private details. The request limit is 1024 bytes including LF. An invalid sequence, challenge, framing or a delay of five seconds closes the session. The device allows up to three active sessions and dispatches up to five requests per second per session. A challenge is issued by the device so host clocks need no alignment for request expiry.

| Operation | Result |
| --- | --- |
| `ping` | Confirms a round trip to the bridge only. |
| `status` | Device, model, GPS quality, backup counts and hotspot status. No coordinates, credentials, route identifiers, SSID or files. |
| `location` | Only GPS data, including coordinates when allowed and valid. A fused estimate without a recent raw fix is labelled `estimated`. |
| `backup.pause` | Request a 60-second offroad pause, returning the remaining seconds. |
| `backup.resume` | Release the pause. Does not enable backup or start a transfer. |

Both backup operations require the local permission, a fresh manager report of the running backup worker, backup enabled, no legacy startup hook, a fresh device state with started false and `IsOffroad=1`. Offroad is software state, not a gearbox reading. The pause is checked before a home pass and between upload chunks. A response acknowledges the request, not termination of an SMB operation already in flight. Pause state expires by the local monotonic clock, becomes invalid on reboot or permission removal, and is ignored by onroad transfers. Backup polls every 30 seconds. There is no automatic command retry.

## Interpreting a sample

The bridge uses conflated subscriptions and reads the bundled JetLink runtime record. The Mac should display `unknown` on stale or conflicting data. A configured USB device, a ready accelerator and a currently selected model are separate facts. A large-model bit alone cannot identify the external accelerator. Model samples older than 250 ms, GPS samples older than 500 ms and device or manager messages older than two seconds are dropped. These limits apply to this status display only. All age calculations use the sender's monotonic clock. GPS message age is not the age of the last satellite fix.

`execution_ms` is the latest modeld execution sample. The Mac request RTT and the model's execution time are different measurements. Backup counts reflect local state.json entries and may overlap. A running process may be idle. The bridge caches counts and the NetworkManager hotspot observation for up to five seconds. Unknown values are null or explicitly labelled unknown.

The offline tests under `tests/test_bridge.py` use temporary state and substitute message sources. With the project's pycapnp and opendbc schemas available, they also serialize and decode all five cereal topics. Real USB timing, network switching, vehicle operation and live backups remain untested.
