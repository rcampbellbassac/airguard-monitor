"""AirGuard local Bluetooth telemetry collector, Home Assistant MQTT publisher, and dashboard."""
import argparse
import asyncio
import csv
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import Event, Lock, Thread
import time
import urllib.error
import urllib.parse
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


def peer_has_fresh_reading(peer_files: list[Path], sensor_id: str, max_age: float, now_wall: float) -> bool:
    """Return True if any peer receiver snapshot already holds a fresh reading for sensor_id."""
    if not peer_files or max_age <= 0:
        return False
    for pf in peer_files:
        try:
            snap = json.loads(pf.read_text())
        except (OSError, ValueError):
            continue
        for obs in snap.get("sensors") or []:
            if obs.get("id") != sensor_id:
                continue
            if not valid_readings(obs):
                continue
            ts = parse_ts(obs.get("reading_at") or obs.get("last_seen"))
            if ts and (now_wall - ts) <= max_age:
                return True
    return False


async def scan(
    config,
    client,
    receiver,
    state_file,
    key_file: Path | None = None,
    poll_interval: float = 60.0,
    peer_state_files: list[Path] | None = None,
    peer_stale_after: float = 600.0,
):
    from bleak import BleakScanner

    peer_files = list(peer_state_files or [])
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
    last_bt_recovery = -1800.0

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
            now_wall = time.time()
            due_sensors = []
            for sensor_id, sk in sensor_keys.items():
                if peer_has_fresh_reading(peer_files, sensor_id, peer_stale_after, now_wall):
                    continue
                last_seen_ts = parse_ts(seen.get(sensor_id, {}).get("last_seen"))
                if seen and last_seen_ts and (now_wall - last_seen_ts) > 600:
                    continue
                due_sensors.append((sensor_id, sk))
            if not due_sensors:
                consecutive_fail_cycles = 0
                continue
            await asyncio.sleep(1.0)
            attempted = 0
            succeeded = 0
            for sensor_id, sk in due_sensors:
                addr = config["sensors"][sensor_id]["bluetooth"]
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
                rssis = [
                    seen[sid]["rssi"]
                    for sid, _ in due_sensors
                    if isinstance(seen.get(sid, {}).get("rssi"), (int, float))
                ]
                cooldown = 600.0 if (rssis and max(rssis) >= -72) else 1800.0
                if consecutive_fail_cycles >= 3 and (time.monotonic() - last_bt_recovery) >= cooldown:
                    devices.clear()
                    action = await recover_bluetooth(set(addresses.keys()))
                    LOG.warning("BlueZ recovery after %d failed poll cycles: %s", consecutive_fail_cycles, action)
                    consecutive_fail_cycles = 0
                    last_bt_recovery = time.monotonic()
                    next_poll = time.monotonic() + 20.0


RANGE_SECONDS = {
    "6h": 6 * 3600,
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "all": 0,
}


class HistoryStore:
    """Thread-safe SQLite time-series store for AirGuard sensor readings."""

    def __init__(self, db_path: Path):
        self.db_path = db_path.expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS readings (
                sensor_id TEXT NOT NULL,
                ts INTEGER NOT NULL,
                temperature REAL,
                humidity REAL,
                battery INTEGER,
                source TEXT,
                PRIMARY KEY (sensor_id, ts)
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings(ts)")
        self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def record(self, sensor_id: str, ts_val, temperature, humidity, battery, source: str | None = None):
        ts_int = int(round(parse_ts(ts_val)))
        if ts_int < 1_000_000_000:
            return
        if temperature is None and humidity is None:
            return
        bat_int = int(round(battery)) if isinstance(battery, (int, float)) else None
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO readings (sensor_id, ts, temperature, humidity, battery, source)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sensor_id, ts_int, temperature, humidity, bat_int, source or None),
            )
            self._conn.commit()

    def latest_per_sensor(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT r.sensor_id, r.ts, r.temperature, r.humidity, r.battery, r.source
                FROM readings r
                INNER JOIN (
                    SELECT sensor_id, MAX(ts) AS max_ts FROM readings GROUP BY sensor_id
                ) m ON r.sensor_id = m.sensor_id AND r.ts = m.max_ts
                """
            ).fetchall()
        for sid, ts, temp, hum, bat, src in rows:
            out[sid] = {
                "temperature": temp,
                "humidity": hum,
                "battery": bat,
                "updated_at": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
                "source": src,
            }
        return out

    def _fetch_rows(self, since: int, sensor_filter: str | None):
        with self._lock:
            if sensor_filter:
                return self._conn.execute(
                    "SELECT sensor_id, ts, temperature, humidity, battery, source FROM readings WHERE ts >= ? AND sensor_id = ? ORDER BY ts ASC",
                    (since, sensor_filter),
                ).fetchall()
            return self._conn.execute(
                "SELECT sensor_id, ts, temperature, humidity, battery, source FROM readings WHERE ts >= ? ORDER BY ts ASC",
                (since,),
            ).fetchall()

    def query(self, range_key: str, sensor_filter: str | None, max_points: int, sensor_labels: dict[str, str]) -> dict:
        key = range_key if range_key in RANGE_SECONDS else "24h"
        now_int = int(time.time())
        span = RANGE_SECONDS[key]
        since = (now_int - span) if span > 0 else 0
        max_pts = max(60, min(int(max_points), 1000))
        rows = self._fetch_rows(since, sensor_filter)

        by_sensor: dict[str, list[tuple]] = {}
        for row in rows:
            by_sensor.setdefault(row[0], []).append(row)

        sensors_out: dict[str, dict] = {}
        target_ids = [sensor_filter] if (sensor_filter and sensor_filter in sensor_labels) else list(sensor_labels.keys())
        for sid in target_ids:
            srows = by_sensor.get(sid, [])
            temps = [r[2] for r in srows if r[2] is not None]
            hums = [r[3] for r in srows if r[3] is not None]
            stats = {
                "temp_min": round(min(temps), 2) if temps else None,
                "temp_max": round(max(temps), 2) if temps else None,
                "temp_avg": round(sum(temps) / len(temps), 2) if temps else None,
                "temp_delta": round(temps[-1] - temps[0], 2) if len(temps) >= 2 else None,
                "hum_min": round(min(hums), 2) if hums else None,
                "hum_max": round(max(hums), 2) if hums else None,
                "hum_avg": round(sum(hums) / len(hums), 2) if hums else None,
                "hum_delta": round(hums[-1] - hums[0], 2) if len(hums) >= 2 else None,
            }
            if len(srows) > max_pts:
                first_ts, last_ts = srows[0][1], srows[-1][1]
                bucket = max(1, int(math.ceil((last_ts - first_ts + 1) / max_pts)))
                buckets: dict[int, list[tuple]] = {}
                for r in srows:
                    b = (r[1] - first_ts) // bucket
                    buckets.setdefault(b, []).append(r)
                points = []
                for b in sorted(buckets):
                    grp = buckets[b]
                    gt = [r[2] for r in grp if r[2] is not None]
                    gh = [r[3] for r in grp if r[3] is not None]
                    gb = [r[4] for r in grp if r[4] is not None]
                    points.append(
                        {
                            "ts": grp[len(grp) // 2][1],
                            "t": round(sum(gt) / len(gt), 2) if gt else None,
                            "h": round(sum(gh) / len(gh), 2) if gh else None,
                            "b": int(round(sum(gb) / len(gb))) if gb else None,
                        }
                    )
            else:
                points = [
                    {
                        "ts": r[1],
                        "t": round(r[2], 2) if r[2] is not None else None,
                        "h": round(r[3], 2) if r[3] is not None else None,
                        "b": r[4],
                    }
                    for r in srows
                ]
            sensors_out[sid] = {
                "id": sid,
                "label": sensor_labels.get(sid, sid),
                "count": len(srows),
                "stats": stats,
                "points": points,
            }

        recent = [
            {
                "ts": r[1],
                "sensor_id": r[0],
                "label": sensor_labels.get(r[0], r[0]),
                "t": round(r[2], 2) if r[2] is not None else None,
                "h": round(r[3], 2) if r[3] is not None else None,
                "b": r[4],
                "source": r[5],
            }
            for r in reversed(rows[-150:])
        ]
        effective_since = since or (rows[0][1] if rows else now_int - 86400)
        return {
            "range": key,
            "since": effective_since,
            "until": now_int,
            "sensors": sensors_out,
            "recent": recent,
        }

    def export_csv(self, range_key: str, sensor_filter: str | None, sensor_labels: dict[str, str]) -> bytes:
        key = range_key if range_key in RANGE_SECONDS else "24h"
        span = RANGE_SECONDS[key]
        since = (int(time.time()) - span) if span > 0 else 0
        rows = self._fetch_rows(since, sensor_filter)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["timestamp_utc", "sensor_id", "label", "temperature_c", "temperature_f", "humidity_pct", "battery_pct", "source"])
        for sid, ts, temp, hum, bat, src in rows:
            ts_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
            tf = round(temp * 9.0 / 5.0 + 32.0, 2) if temp is not None else ""
            writer.writerow([ts_iso, sid, sensor_labels.get(sid, sid), "" if temp is None else temp, tf, "" if hum is None else hum, "" if bat is None else bat, src or ""])
        return buf.getvalue().encode("utf-8")


def serve(config, address, port, state_files, history_db: Path | None = None):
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
    sensor_labels = {sid: s["label"] for sid, s in config["sensors"].items()}
    topics = {
        sensor["zigbee_topic"]: sensor_id
        for sensor_id, sensor in config["sensors"].items()
        if sensor.get("zigbee_topic")
    }
    receiver_prefix = f"{config['prefix']}/receiver/"
    sensor_prefix = f"{config['prefix']}/sensor/"
    receivers = {}
    lock = Lock()
    history = HistoryStore(history_db) if history_db else None
    stop_event = Event()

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

    if history:
        for sid, prev in history.latest_per_sensor().items():
            if sid in sensors:
                apply_reading(sensors[sid], prev, prev.get("source") or "", prev.get("updated_at"))

    def merge_state():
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
                    if history and valid_readings(obs) and obs.get("reading_at"):
                        history.record(
                            sid,
                            obs["reading_at"],
                            obs.get("temperature"),
                            obs.get("humidity"),
                            obs.get("battery"),
                            receiver_id,
                        )
        with lock:
            for sid, reading in merged.items():
                if reading.get("temperature") is not None:
                    apply_reading(sensors[sid], reading, reading.get("source") or "", reading.get("updated_at"))
                    if history and reading.get("updated_at"):
                        history.record(
                            sid,
                            reading["updated_at"],
                            reading.get("temperature"),
                            reading.get("humidity"),
                            reading.get("battery"),
                            reading.get("source"),
                        )
        return merged, snapshots

    def recorder_loop():
        while not stop_event.wait(30.0):
            try:
                merge_state()
            except Exception as exc:
                LOG.warning("history recorder error: %s", exc)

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
        extensions_map = {
            **SimpleHTTPRequestHandler.extensions_map,
            ".webmanifest": "application/manifest+json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
        }

        def end_headers(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/sw.js":
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Service-Worker-Allowed", "/")
            elif path in ("/manifest.webmanifest", "/", "/index.html", "/style.css", "/app.js"):
                self.send_header("Cache-Control", "no-cache")
            super().end_headers()

        def _send_bytes(self, data: bytes, content_type: str, extra_headers: dict | None = None):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path == "/api/state":
                merged, snapshots = merge_state()
                data = json.dumps({"sensors": list(merged.values()), "receivers": list(snapshots.values())}).encode()
                self._send_bytes(data, "application/json; charset=utf-8")
                return
            if path == "/api/history":
                qs = urllib.parse.parse_qs(parsed.query)
                rng = (qs.get("range") or ["24h"])[0]
                sensor_filter = (qs.get("sensor") or [None])[0]
                if sensor_filter and not SAFE_ID.fullmatch(sensor_filter):
                    sensor_filter = None
                try:
                    max_pts = int((qs.get("max_points") or ["360"])[0])
                except ValueError:
                    max_pts = 360
                if history:
                    payload = history.query(rng, sensor_filter, max_pts, sensor_labels)
                else:
                    now_int = int(time.time())
                    payload = {
                        "range": rng,
                        "since": now_int - 86400,
                        "until": now_int,
                        "sensors": {
                            sid: {"id": sid, "label": lbl, "count": 0, "stats": {}, "points": []}
                            for sid, lbl in sensor_labels.items()
                        },
                        "recent": [],
                    }
                self._send_bytes(json.dumps(payload).encode(), "application/json; charset=utf-8")
                return
            if path == "/api/history.csv":
                qs = urllib.parse.parse_qs(parsed.query)
                rng = (qs.get("range") or ["24h"])[0]
                sensor_filter = (qs.get("sensor") or [None])[0]
                if sensor_filter and not SAFE_ID.fullmatch(sensor_filter):
                    sensor_filter = None
                csv_bytes = history.export_csv(rng, sensor_filter, sensor_labels) if history else b""
                fname = f"airguard-history-{rng}.csv"
                self._send_bytes(
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": f'attachment; filename="{fname}"'},
                )
                return
            return super().do_GET()

    client = open_mqtt(config, subscribe, receive) if config.get("mqtt") else None
    recorder = None
    if history:
        merge_state()
        recorder = Thread(target=recorder_loop, daemon=True)
        recorder.start()
    try:
        with ThreadingHTTPServer((address, port), partial(Handler, directory=STATIC)) as server:
            server.serve_forever()
    finally:
        stop_event.set()
        if recorder:
            recorder.join(timeout=2.0)
        if history:
            history.close()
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
    scanner.add_argument(
        "--peer-state-file",
        type=Path,
        action="append",
        default=[],
        help="Skip active BLE polling for a sensor while a peer snapshot holds a fresh reading",
    )
    scanner.add_argument(
        "--peer-stale-after",
        type=float,
        default=600.0,
        help="Seconds before a peer reading is considered stale and fallback polling activates",
    )
    dashboard = commands.add_parser("serve")
    dashboard.add_argument("--bind", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8731)
    dashboard.add_argument("--state-file", type=Path, action="append", default=[], help="Include a local receiver snapshot")
    dashboard.add_argument("--history-db", type=Path, help="SQLite database file for recording and serving reading history")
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
        serve(config, args.bind, args.port, args.state_file, history_db=args.history_db)
        return
    if not SAFE_ID.fullmatch(args.receiver):
        parser.error("--receiver must contain only letters, numbers, underscores or hyphens")
    if not config.get("mqtt") and not args.state_file:
        parser.error("the scanner needs MQTT or --state-file")
    key_file = args.key_file or (Path(config["key_file"]) if config.get("key_file") else None)
    client = open_mqtt(config) if config.get("mqtt") else None
    try:
        asyncio.run(
            scan(
                config,
                client,
                args.receiver,
                args.state_file,
                key_file=key_file,
                poll_interval=args.poll_interval,
                peer_state_files=args.peer_state_file,
                peer_stale_after=args.peer_stale_after,
            )
        )
    finally:
        if client:
            client.disconnect()
            client.loop_stop()


if __name__ == "__main__":
    main()
