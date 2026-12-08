"""AirGuard Bluetooth visibility collector and local Zigbee telemetry dashboard."""
import argparse
import asyncio
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
from threading import Lock

import paho.mqtt.client as mqtt

STATIC = Path(__file__).resolve().parent / "static"
SAFE_ID = re.compile(r"[a-zA-Z0-9_-]+")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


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


async def scan(config, client, receiver, state_file):
    from bleak import BleakScanner

    addresses = {
        sensor["bluetooth"].upper(): sensor_id
        for sensor_id, sensor in config["sensors"].items()
        if sensor.get("bluetooth")
    }
    seen = {}

    def observe(device, advertisement):
        sensor_id = addresses.get(device.address.upper())
        if sensor_id:
            seen[sensor_id] = {"id": sensor_id, "rssi": advertisement.rssi, "last_seen": utc_now()}

    async with BleakScanner(observe):
        while True:
            await asyncio.sleep(15)
            state = {"id": receiver, "label": receiver, "updated_at": utc_now(), "sensors": list(seen.values())}
            payload = json.dumps(state)
            if state_file:
                staging = state_file.with_suffix(".tmp")
                staging.write_text(payload)
                staging.replace(state_file)
            if client and client.is_connected():
                client.publish(f"{config['prefix']}/receiver/{receiver}", payload, qos=1, retain=True)


def serve(config, address, port, state_files):
    sensors = {
        sensor_id: {"id": sensor_id, "label": sensor["label"], "temperature": None, "humidity": None, "updated_at": None}
        for sensor_id, sensor in config["sensors"].items()
    }
    topics = {
        sensor["zigbee_topic"]: sensor_id
        for sensor_id, sensor in config["sensors"].items()
        if sensor.get("zigbee_topic")
    }
    receiver_prefix = f"{config['prefix']}/receiver/"
    receivers = {}
    lock = Lock()

    def subscribe(client, userdata, flags, reason, properties):
        if not reason.is_failure:
            client.subscribe([(topic, 1) for topic in [*topics, receiver_prefix + "+"]])

    def receive(client, userdata, message):
        try:
            payload = json.loads(message.payload)
        except (ValueError, UnicodeError):
            return
        if not isinstance(payload, dict):
            return
        with lock:
            if sensor_id := topics.get(message.topic):
                values = {}
                for field, low, high in (("temperature", -100, 150), ("humidity", 0, 100)):
                    value = payload.get(field)
                    if type(value) in (int, float) and low <= value <= high and math.isfinite(value):
                        values[field] = value
                if values:
                    sensors[sensor_id].update(values, updated_at=payload.get("last_seen") or (None if message.retain else utc_now()))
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
                readings = [reading.copy() for reading in sensors.values()]
            for state_file in state_files:
                try:
                    state = json.loads(state_file.read_text())
                except (OSError, ValueError):
                    continue
                if isinstance(state, dict) and isinstance(state.get("id"), str) and isinstance(state.get("sensors"), list):
                    snapshots[state["id"]] = state
            data = json.dumps({"sensors": readings, "receivers": list(snapshots.values())}).encode()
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    scanner = commands.add_parser("scan")
    scanner.add_argument("--receiver", required=True)
    scanner.add_argument("--state-file", type=Path, help="Also write an atomic snapshot for local monitoring")
    dashboard = commands.add_parser("serve")
    dashboard.add_argument("--bind", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8731)
    dashboard.add_argument("--state-file", type=Path, action="append", default=[], help="Include a local receiver snapshot")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    if args.command == "serve":
        serve(config, args.bind, args.port, args.state_file)
        return
    if not SAFE_ID.fullmatch(args.receiver):
        parser.error("--receiver must contain only letters, numbers, underscores or hyphens")
    if not config.get("mqtt") and not args.state_file:
        parser.error("the scanner needs MQTT or --state-file")
    client = open_mqtt(config) if config.get("mqtt") else None
    try:
        asyncio.run(scan(config, client, args.receiver, args.state_file))
    finally:
        if client:
            client.disconnect()
            client.loop_stop()


if __name__ == "__main__":
    main()
