# AirGuard Monitor

A private dashboard for SONOFF AirGuard TH (SNZB-02DR2). A Linux receiver scans for configured Bluetooth addresses and sends sighting time and RSSI over MQTT. The dashboard shows sightings from each receiver and can display actual temperature and humidity from configured Zigbee2MQTT topics.

## What the sensor transports expose

- **Bluetooth:** The public advertisements observed on this model identify devices. CoolKit's GATT service exposes proprietary characteristics. This project has no verified BLE measurement decoder and publishes sightings only.
- **Zigbee:** Zigbee2MQTT supports the model's standard temperature and humidity reports and creates Home Assistant entities through its MQTT discovery. Enable Zigbee2MQTT Home Assistant discovery, pair each sensor, and use the corresponding device state topic in the dashboard config. The same MQTT broker can carry both kinds of messages.
- SONOFF documents that Zigbee pairing disables Bluetooth Proximity Mode. Bluetooth visibility can therefore disappear after a sensor joins Zigbee. The two receiver cards show their last observations and the time of the latest receiver update.

See the [protocol investigation](PROTOCOL.md), [device manual](https://support.sonoff.tech/snzb-02dr2-usermanual/) and the [Zigbee2MQTT device reference](https://www.zigbee2mqtt.io/devices/SNZB-02DR2.html).

## Run

Requires Python 3.10+, an MQTT broker, and BlueZ with a powered Bluetooth adapter on each Linux receiver. Run the dashboard on a host with access to the broker.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.json config.json
```

Set the broker, topic prefix, and sensor channels in the ignored `config.json`. Give the two sensors stable IDs, which are used in messages instead of their Bluetooth addresses. Configure one receiver ID per machine. Supply broker credentials through the service environment using `AIRGUARD_MQTT_USERNAME` and `AIRGUARD_MQTT_PASSWORD`. Enable TLS for remote broker links where available. Restrict receiver MQTT accounts to publishing their own receiver topic and dashboard accounts to reading the configured topics.

```sh
.venv/bin/python monitor.py scan --receiver receiver-1
.venv/bin/python monitor.py serve
```

Use a service supervisor to run the receiver command on each machine and the dashboard command once. The dashboard listens on loopback port 8731 by default. For remote access, front it with an authenticated reverse proxy. Protect both the page and `/api/state`. Keep runtime settings, MQTT traffic, and sensor readings out of the public repository.

For a standalone receiver, omit the `mqtt` block and pass `--state-file /path/to/private/state.json` to the scan command. The parent directory must already exist. The scanner updates the file every 15 seconds and does not need network access in this mode.
Pass `serve --state-file /path/to/private/state.json` to include that receiver in the dashboard without MQTT. Repeat the option for multiple local snapshots.
