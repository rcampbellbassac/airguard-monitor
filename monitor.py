"""AirGuard local Bluetooth telemetry collector, Home Assistant MQTT publisher, and dashboard."""
import argparse
import asyncio
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
from threading import Lock
import time
import urllib.error
import urllib.request

import paho.mqtt.client as mqtt

import coolkit_ble

STATIC = Path(__file__).resolve().parent / "static"
SAFE_ID = re.compile(r"[a-zA-Z0-9_-]+")
LOG = logging.getLogger("airguard")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def parse_ts(value) -> float:
    if not value:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def open_mqtt(config, on_connect=None, on_message=None):
    settings = config["mqtt"]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if username := os.getenv("AIRGUARD_MQTT_USERNAME"):
        client.username_pw_set(username, os.getenv("AIRGUARD_MQTT_PASSWORD"))
    if settings.get("tls"):
        client.tls_set(ca_certs=settings.get("ca_file"))
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect_async(settings["host"], settings.get("port", 1883))
    client.loop_start()
    return client


def load_key_map(key_file: Path | None) -> dict[str, str]:
    if not key_file:
        return {}
    path = key_file.expanduser()
    if not path.exists():
        LOG.warning("key file not found: %s (BLE polling disabled)", path)
        return {}
    raw = json.loads(path.read_text())
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(v, str):
            out[k] = v
        elif isinstance(v, dict) and isinstance(v.get("secretKey"), str):
            out[k] = v["secretKey"]
    return out


def resolve_sensor_key(sensor_id: str, sensor: dict, key_map: dict[str, str]) -> str | None:
    for candidate in (sensor.get("device_id"), sensor_id, sensor.get("bluetooth")):
        if candidate and candidate in key_map:
            return key_map[candidate]
    return None


def publish_ha_discovery(client: mqtt.Client, config: dict):
    """Publish Home Assistant MQTT auto-discovery configs for each sensor."""
    prefix = config["prefix"]
    ha_prefix = config.get("ha_discovery_prefix", "homeassistant")
    metrics = (
        ("temperature", "Temperature", "temperature", "°C", "{{ value_json.temperature }}"),
        ("humidity", "Humidity", "humidity", "%", "{{ value_json.humidity }}"),
        ("battery", "Battery", "battery", "%", "{{ value_json.battery }}"),
        ("rssi", "Signal", "signal_strength", "dBm", "{{ value_json.rssi }}"),
    )
    for sensor_id, sensor in config["sensors"].items():
        if not SAFE_ID.fullmatch(sensor_id):
            continue
        label = sensor.get("label") or sensor_id
        state_topic = f"{prefix}/sensor/{sensor_id}/state"
        device = {
            "identifiers": [f"{prefix}_{sensor_id}"],
            "name": label,
            "manufacturer": "SONOFF",
            "model": "SNZB-02DR2 (AirGuard TH)",
        }
        for key, name, dev_class, unit, tmpl in metrics:
            uid = f"{prefix}_{sensor_id}_{key}"
            cfg = {
                "name": name,
                "unique_id": uid,
                "state_topic": state_topic,
                "value_template": tmpl,
                "device_class": dev_class,
                "state_class": "measurement",
                "unit_of_measurement": unit,
                "device": device,
            }
            if key == "rssi":
                cfg["entity_category"] = "diagnostic"
            client.publish(f"{ha_prefix}/sensor/{uid}/config", json.dumps(cfg), qos=1, retain=True)


def write_state_atomic(state_file: Path | None, payload: str):
    if not state_file:
        return
    state_file.parent.mkdir(parents=True, exist_ok=True)
    staging = state_file.with_suffix(".tmp")
    staging.write_text(payload)
    staging.replace(state_file)


def valid_readings(payload: dict) -> dict:
    values = {}
    for field, low, high in (("temperature", -100, 150), ("humidity", 0, 100), ("battery", 0, 100)):
        value = payload.get(field)
        if type(value) in (int, float) and low <= value <= high and math.isfinite(value):
            values[field] = value
    return values


async def _run_btctl(*args: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "bluetoothctl",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, out.decode("utf-8", errors="replace")
    except Exception as exc:
        return -1, str(exc)


async def recover_bluetooth(sensor_addrs: set[str]) -> str:
    """Self-heal a wedged BlueZ adapter without interrupting unrelated Bluetooth devices."""
    rc, out = await _run_btctl("devices", "Connected")
    other_connected = []
    if rc == 0:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "Device":
                mac = parts[1].upper()
                if mac not in sensor_addrs:
                    other_connected.append(mac)
    if other_connected:
        for mac in sorted(sensor_addrs):
            await _run_btctl("remove", mac)
        await asyncio.sleep(1.0)
        return f"removed cached sensor devices (kept {len(other_connected)} unrelated BT connection(s))"
    await _run_btctl("power", "off")
    await asyncio.sleep(2.0)
    await _run_btctl("power", "on")
    await asyncio.sleep(2.0)
    return "power-cycled Bluetooth adapter"


async def scan(config, client, receiver, state_file, key_file: Path | None = None, poll_interval: float = 60.0):
    from bleak import BleakScanner

    key_map = load_key_map(key_file)
    addresses = {
        sensor["bluetooth"].upper(): sensor_id
        for sensor_id, sensor in config["sensors"].items()
        if sensor.get("bluetooth")
    }
    sensor_keys = {
        sensor_id: key
        for sensor_id, sensor in config["sensors"].items()
        if sensor.get("bluetooth") and (key := resolve_sensor_key(sensor_id, sensor, key_map))
    }
    seen: dict[str, dict] = {}
    if state_file and state_file.exists():
        try:
            prev = json.loads(state_file.read_text())
            for obs in prev.get("sensors") or []:
                sid = obs.get("id")
                if sid in config["sensors"]:
                    seen[sid] = dict(obs)
        except (OSError, ValueError):
            pass
    devices: dict[str, object] = {}
    discovery_published = False

    def observe(device, advertisement):
        sensor_id = addresses.get(device.address.upper())
        if sensor_id:
            devices[sensor_id] = device
            entry = seen.setdefault(sensor_id, {"id": sensor_id})
            entry["rssi"] = advertisement.rssi
            entry["last_seen"] = utc_now()

    def flush():
        nonlocal discovery_published
        state = {"id": receiver, "label": receiver, "updated_at": utc_now(), "sensors": list(seen.values())}
        payload = json.dumps(state)
        write_state_atomic(state_file, payload)
        if client and client.is_connected():
            if not discovery_published:
                publish_ha_discovery(client, config)
                discovery_published = True
            client.publish(f"{config['prefix']}/receiver/{receiver}", payload, qos=1, retain=True)

    next_poll = 0.0
    scan_window = 15.0
    consecutive_fail_cycles = 0
    last_bt_recovery = -600.0

    while True:
        # 1) Passive BLE advertisement scan window (updates RSSI + last_seen)
        try:
            async with BleakScanner(observe):
                await asyncio.sleep(scan_window)
        except Exception as exc:
            LOG.warning("BLE scan window error: %s", exc)
            await asyncio.sleep(5.0)
        flush()

        # 2) Periodic authenticated CoolKit BLE poll (scanner paused to avoid BlueZ contention)
        now = time.monotonic()
        if sensor_keys and now >= next_poll:
            next_poll = now + max(poll_interval, 20.0)
            await asyncio.sleep(1.0)
            attempted = 0
            succeeded = 0
            now_wall = time.time()
            for sensor_id, sk in sensor_keys.items():
                addr = config["sensors"][sensor_id]["bluetooth"]
                last_seen_ts = parse_ts(seen.get(sensor_id, {}).get("last_seen"))
                if seen and last_seen_ts and (now_wall - last_seen_ts) > 600:
                    continue
                attempted += 1
                reading = None
                last_exc = None
                for attempt in range(2):
                    try:
                        dev = devices.get(sensor_id) if attempt == 0 else None
                        reading = await coolkit_ble.poll_sensor(addr, sk, device=dev)
                        break
                    except Exception as exc:
                        last_exc = exc
                        devices.pop(sensor_id, None)
                        if attempt == 0:
                            await asyncio.sleep(2.0)
                if reading is not None:
                    ts = utc_now()
                    entry = seen.setdefault(sensor_id, {"id": sensor_id})
                    entry.update(
                        temperature=reading["temperature"],
                        humidity=reading["humidity"],
                        battery=reading["battery"],
                        reading_at=ts,
                        last_seen=ts,
                    )
                    succeeded += 1
                    LOG.info(
                        "polled %s: %.2f C, %.2f%% RH, %d%% bat",
                        sensor_id,
                        reading["temperature"],
                        reading["humidity"],
                        reading["battery"],
                    )
                    flush()
                    if client and client.is_connected():
                        if not discovery_published:
                            publish_ha_discovery(client, config)
                            discovery_published = True
                        pub = {
                            "temperature": reading["temperature"],
                            "humidity": reading["humidity"],
                            "battery": reading["battery"],
                            "rssi": entry.get("rssi"),
                            "receiver": receiver,
                            "updated_at": ts,
                        }
                        client.publish(
                            f"{config['prefix']}/sensor/{sensor_id}/state",
                            json.dumps(pub),
                            qos=1,
                            retain=True,
                        )
                else:
                    LOG.warning("BLE poll failed for %s: %s: %s", sensor_id, type(last_exc).__name__, last_exc)
                await asyncio.sleep(1.5)
            flush()
            if succeeded > 0:
                consecutive_fail_cycles = 0
            elif attempted > 0:
                consecutive_fail_cycles += 1
                if consecutive_fail_cycles >= 3 and (time.monotonic() - last_bt_recovery) >= 600.0:
                    devices.clear()
                    action = await recover_bluetooth(set(addresses.keys()))
                    LOG.warning("BlueZ recovery after %d failed poll cycles: %s", consecutive_fail_cycles, action)
                    consecutive_fail_cycles = 0
                    last_bt_recovery = time.monotonic()
                    next_poll = time.monotonic() + 20.0


def serve(config, address, port, state_files):
    sensors = {
        sensor_id: {
            "id": sensor_id,
            "label": sensor["label"],
            "temperature": None,
            "humidity": None,
            "battery": None,
            "updated_at": None,
            "source": None,
        }
        for sensor_id, sensor in config["sensors"].items()
    }
    topics = {
        sensor["zigbee_topic"]: sensor_id
        for sensor_id, sensor in config["sensors"].items()
        if sensor.get("zigbee_topic")
    }
    receiver_prefix = f"{config['prefix']}/receiver/"
    sensor_prefix = f"{config['prefix']}/sensor/"
    receivers = {}
    lock = Lock()

    def apply_reading(target: dict, payload: dict, source: str, ts_value):
        values = valid_readings(payload)
        if not values:
            return
        new_ts = parse_ts(ts_value)
        cur_ts = parse_ts(target.get("updated_at"))
        if target.get("temperature") is None or new_ts >= cur_ts:
            target.update(values)
            if ts_value:
                target["updated_at"] = ts_value
            target["source"] = source

    def subscribe(client, userdata, flags, reason, properties):
        if not reason.is_failure:
            subs = [(topic, 1) for topic in topics]
            subs.append((receiver_prefix + "+", 1))
            subs.append((sensor_prefix + "+/state", 1))
            client.subscribe(subs)

    def receive(client, userdata, message):
        try:
            payload = json.loads(message.payload)
        except (ValueError, UnicodeError):
            return
        if not isinstance(payload, dict):
            return
        with lock:
            if sensor_id := topics.get(message.topic):
                ts = payload.get("last_seen") or (None if message.retain else utc_now())
                apply_reading(sensors[sensor_id], payload, "zigbee", ts)
            elif message.topic.startswith(sensor_prefix) and message.topic.endswith("/state"):
                sensor_id = message.topic.removeprefix(sensor_prefix).removesuffix("/state")
                if sensor_id in sensors:
                    ts = payload.get("updated_at") or (None if message.retain else utc_now())
                    apply_reading(sensors[sensor_id], payload, payload.get("receiver") or "mqtt", ts)
            elif message.topic.startswith(receiver_prefix):
                receiver = message.topic.removeprefix(receiver_prefix)
                if SAFE_ID.fullmatch(receiver) and isinstance(payload.get("sensors"), list):
                    receivers[receiver] = payload

    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/api/state":
                return super().do_GET()
            with lock:
                snapshots = receivers.copy()
                merged = {sid: reading.copy() for sid, reading in sensors.items()}
            for state_file in state_files:
                try:
                    state = json.loads(state_file.read_text())
                except (OSError, ValueError):
                    continue
                if isinstance(state, dict) and isinstance(state.get("id"), str) and isinstance(state.get("sensors"), list):
                    snapshots[state["id"]] = state
            for receiver_id, snap in snapshots.items():
                for obs in snap.get("sensors") or []:
                    sid = obs.get("id")
                    if sid in merged:
                        ts = obs.get("reading_at") or obs.get("last_seen") or snap.get("updated_at")
                        apply_reading(merged[sid], obs, receiver_id, ts)
            with lock:
                for sid, reading in merged.items():
                    if reading.get("temperature") is not None:
                        apply_reading(sensors[sid], reading, reading.get("source") or "", reading.get("updated_at"))
            data = json.dumps({"sensors": list(merged.values()), "receivers": list(snapshots.values())}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    client = open_mqtt(config, subscribe, receive) if config.get("mqtt") else None
    try:
        with ThreadingHTTPServer((address, port), partial(Handler, directory=STATIC)) as server:
            server.serve_forever()
    finally:
        if client:
            client.disconnect()
            client.loop_stop()


def push_ha(state_url: str, ha_url: str, webhook_file: Path, timeout: float = 15.0):
    """Fetch merged sensor state from the local dashboard API and POST it to a local-only HA webhook."""
    wf = webhook_file.expanduser()
    st = wf.stat()
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise RuntimeError(f"{wf} must be mode 600")
    hook = wf.read_text().strip()
    if len(hook) < 24:
        raise RuntimeError(f"{wf} webhook id is too short")
    with urllib.request.urlopen(state_url, timeout=timeout) as resp:
        state_bytes = resp.read()
    # Validate JSON before forwarding
    json.loads(state_bytes)
    req = urllib.request.Request(
        f"{ha_url.rstrip('/')}/api/webhook/{hook}",
        data=state_bytes,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.URLError as exc:
        # Never leak the webhook URL in error output
        raise RuntimeError(f"HA webhook push failed: {type(exc).__name__}: {getattr(exc, 'reason', exc)}") from None


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    scanner = commands.add_parser("scan")
    scanner.add_argument("--receiver", required=True)
    scanner.add_argument("--state-file", type=Path, help="Also write an atomic snapshot for local monitoring")
    scanner.add_argument("--key-file", type=Path, help="Private JSON file mapping device_id -> {secretKey}")
    scanner.add_argument("--poll-interval", type=float, default=60.0, help="Seconds between BLE telemetry polls")
    dashboard = commands.add_parser("serve")
    dashboard.add_argument("--bind", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8731)
    dashboard.add_argument("--state-file", type=Path, action="append", default=[], help="Include a local receiver snapshot")
    pusher = commands.add_parser("push-ha")
    pusher.add_argument("--state-url", default="http://127.0.0.1:8731/api/state")
    pusher.add_argument("--ha-url", required=True, help="Local Home Assistant base URL, e.g. http://homeassistant.local:8123")
    pusher.add_argument("--webhook-file", type=Path, required=True, help="Mode-600 file containing the HA webhook ID")
    args = parser.parse_args()
    if args.command == "push-ha":
        push_ha(args.state_url, args.ha_url, args.webhook_file)
        return
    config = json.loads(args.config.read_text())
    if args.command == "serve":
        serve(config, args.bind, args.port, args.state_file)
        return
    if not SAFE_ID.fullmatch(args.receiver):
        parser.error("--receiver must contain only letters, numbers, underscores or hyphens")
    if not config.get("mqtt") and not args.state_file:
        parser.error("the scanner needs MQTT or --state-file")
    key_file = args.key_file or (Path(config["key_file"]) if config.get("key_file") else None)
    client = open_mqtt(config) if config.get("mqtt") else None
    try:
        asyncio.run(scan(config, client, args.receiver, args.state_file, key_file=key_file, poll_interval=args.poll_interval))
    finally:
        if client:
            client.disconnect()
            client.loop_stop()


if __name__ == "__main__":
    main()
