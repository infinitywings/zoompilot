# Sonata IP link, version 1

The optional bridge provides status and a temporary hold on managed offroad uploads. It has no path for publishing cereal messages, changing driving settings, invoking arbitrary commands or switching the hotspot. A separate optional video process relays the existing encoded front road stream. The native inference protocol is unchanged. The composite USB profile and simultaneous streams have been tested in software only.

## Local USB operation

The bundled JetLink changes match [sonata-usb 9936084](https://github.com/infinitywings/jetlink/commit/99360844fc90f28574c800be32aec61a7a214735). Keep the ordinary USB inference setting. The optional CDC-NCM interface shares one physical cable with the native model interface. The owner still manages configuration, binding and sleep. Losing the physical link or stopping that owner can take down both functions. Both services work independently of the Wi-Fi hotspot and require no cloud login, Internet gateway, DNS server or VPN session. Certificate validity requires working clocks.

On AGNOS 4.9.103 a previous cleanup hit a kernel error freeing a used NCM instance. Keep the updated root helper for any rollback to native-only USB. It detaches the interface from the configuration without deleting its function directory. Check the active configuration and the host route rather than using the existence of a function directory as proof of networking.

These are separate local options, all disabled on a fresh installation. A change of USB profile can interrupt every function on the cable. Evaluate it with the car parked, a verified recovery copy and a separate maintenance path. The owner reads the USB opt-in at startup. Do not toggle it in motion. To return to the original configuration, stop the optional services, remove their enable markers and the USB opt-in, then use the next parked startup and verify the original profile. Retain any identity files.

## Device configuration

All names below are relative to the private, owner-only directory `/data/comma-backup`. Keep these files outside the repository. An installation must supply its own pair of identities. Nothing in this branch creates an identity, changes the network, or enables the bridge on installation.

| File | Purpose |
| --- | --- |
| `usb-network.enabled` | Let the owner add local NCM in native USB mode. Verify `usb_network.applied`, `usb_network.ready`, `udc=configured`, `link=usb` and actual speed. |
| `video.enabled` | Enable the separate road relay on USB TCP 43872. Shares the paired TLS identity only. No video is sent without a client. |
| `bridge/bind` | One local IPv4 address on the intended network. The listener uses TCP 43871. The allowed ranges are RFC 1918, loopback, link-local and shared 100.64/10. Wildcards and public addresses are rejected. |
| `bridge/identity.pem`, `bridge/identity.key` | Server certificate for DNS name `sonata-comma` with serverAuth and matching mode 0600 key. |
| `bridge/ca.pem` | Dedicated pair CA. Its only client certificate belongs to the Mac and has clientAuth. |
| `bridge.enabled` | Explicit manager opt-in, independent of the backup and hotspot UI. Remove this marker to stop the service. Restart the service after identity or bind changes. |
| `bridge/allow-location` | Optional permission for the separate location request. Omit by default. |
| `bridge/allow-backup` | Optional permission to request or release a short offroad upload pause. Omit by default. |

For USB commands set `bridge/bind` to the device address `192.168.60.1`. The two listeners check the current owner heartbeat, native profile, actual interface name and index, local address and peer subnet. The Mac client should pin each socket to the matching USB interface. No wildcard listener or automatic Wi-Fi fallback is used. Keep this subnet clear on both hosts.

### Video wire format

The [relay](video.py) runs separately from the bridge and only subscribes to `qNarrowRoadEncodeData` after mutual TLS 1.3 and ALPN `sonata-road/1`. It uses the existing H.264 encoder output without starting a camera or transcoding. It ignores cabin, other codecs, invalid messages and samples older than 300 ms by the sender's monotonic clock. If the topic is idle, the relay produces no imagery. The client must invalidate its last frame on timeout or disconnect.

Each packet contains a network-order `!4sIIQHHBI` header followed by one Annex B access unit up to 512 KiB. Fields are magic `SR01`, camera frame ID, encoder sequence, capture timestamp in device monotonic nanoseconds, width, height, IDR flag and payload length. The viewer returns only the four-byte sequence number. After any gap the relay waits for an IDR including SPS and PPS. Only one viewer and one outstanding unit are supported. A missing acknowledgment times out in 300 ms. A two-second gap without a usable packet ends the video session. Video cannot carry commands.

The source is [the narrow road recording topic](https://github.com/zoompilot/zoompilot/blob/f118ede1d7e1e312bcc5ef0f70908530eaf3a71c/openpilot/system/loggerd/loggerd.h) with [the encoder's frame metadata](https://github.com/zoompilot/zoompilot/blob/f118ede1d7e1e312bcc5ef0f70908530eaf3a71c/openpilot/system/loggerd/encoder/encoder.cc). Live publication, delivered resolution and the effect on inference deadlines require separate hardware validation.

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
