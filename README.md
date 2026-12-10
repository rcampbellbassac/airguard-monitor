# AirGuard Monitor

A private dashboard and local telemetry collector for SONOFF AirGuard TH (SNZB-02DR2). Linux receivers scan for configured Bluetooth addresses (sighting time and RSSI) and poll live temperature, relative humidity, and battery percentage directly over local CoolKit BLE — no vendor phone app and no cloud polling. Readings can feed the built-in dashboard and Home Assistant (via MQTT Auto-Discovery).

## Supported transports

- **Local Bluetooth (CoolKit BLE):** Passive advertisements report visibility and RSSI. With each sensor's 32-hex-char `secretKey` (`MD5(device_apikey)`) stored in a private local key file outside Git, `monitor.py scan` authenticates locally (`cmd 0 -> 1 -> 2 -> 3`) and reads live battery (`0x0101 -> 0x0102`) and temperature/humidity (`0x0110 -> 0x0111`).
- **Home Assistant MQTT Auto-Discovery:** When an `mqtt` block is configured, `monitor.py scan` publishes retained Home Assistant discovery configs (`homeassistant/sensor/<prefix>_<id>_{temperature,humidity,battery,rssi}/config`) and state payloads (`<prefix>/sensor/<id>/state`).
- **Home Assistant local webhook (no MQTT broker or HA token required):** Install [ha-package/airguard.yaml](ha-package/airguard.yaml) in Home Assistant's `packages/` directory, add `airguard_webhook: <secret>` to `secrets.yaml`, and periodically run `monitor.py push-ha --ha-url http://homeassistant.local:8123 --webhook-file /path/to/mode600/webhook_id`.
- **Zigbee (optional):** Standard Zigbee2MQTT topics remain supported alongside or instead of BLE. Note that SONOFF documents that joining Zigbee disables Bluetooth Proximity Mode.

See [PROTOCOL.md](PROTOCOL.md) for the full CoolKit BLE protocol derivation and [research/README.md](research/README.md) for standalone BLE tools.

## Run

Requires Python 3.10+ and BlueZ with a powered Bluetooth adapter on each Linux receiver. An MQTT broker is optional.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.json config.json
```

Set sensor labels, Bluetooth addresses, `device_id`s, and `key_file` (pointing to a private mode-600 JSON map of `device_id -> {"secretKey": "..."}`) in the ignored `config.json`. Supply MQTT credentials through the service environment using `AIRGUARD_MQTT_USERNAME` and `AIRGUARD_MQTT_PASSWORD`.

```sh
.venv/bin/python monitor.py scan --receiver receiver-1 --state-file /path/to/private/state.json
.venv/bin/python monitor.py serve --state-file /path/to/private/state.json --history-db /path/to/private/history.db
```

Repeat `--state-file` on `serve` to merge snapshots from multiple receivers (the dashboard displays the freshest reading across all receivers and MQTT). Pass `--history-db` to record time-series readings in SQLite and power the interactive charts, range summaries, history table, and CSV export (`/api/history`, `/api/history.csv`). Secondary receivers can pass `--peer-state-file` to stay passive while a primary receiver’s readings are fresh and fall back to active BLE polling automatically if the primary goes offline. The dashboard is an installable dark/light PWA listening on loopback port `8731` by default; front it with an authenticated reverse proxy for remote access, and keep runtime configs, keys, and readings out of Git.
