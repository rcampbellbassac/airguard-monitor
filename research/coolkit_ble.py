#!/usr/bin/env python3
"""
CoolKit (eWeLink) BLE protocol — clean-room reimplementation for SONOFF SNZB-02DR2.

Reconstructed from the public eWeLink Android APK (Hermes bundle
`index.android.bundle` + `classes5.dex`) and live-verified against SONOFF
SNZB-02DR2 (AirGuard TH, UIID 7038) hardware. See ../PROTOCOL.md for details.

Verified wire protocol (service 0000aaaa, TX 0000bbb0, RX 0000bbb1):
  * Frame: <uint16 LE cmd_id><uint16 LE data_len><data[data_len]>
  * Key: `secretKey` is a 32-char hex string equal to MD5(device_apikey).
    The 16-byte raw AES-128 / XOR key is `bytes.fromhex(secretKey)`.
    AES-128-CBC uses PKCS7 padding and static IV `b"0000000000000000"`.
  * Negotiate ATT MTU 247; write frames > 20 bytes in 20-byte chunks with
    write-without-response.
  * getDeviceInfo (cmd 9 -> cmd 10, unauthenticated):
      [1B len][deviceid ascii][1B len][enc_apikey b64][1B len][enc_chipid b64]
    Both `apikey` (36-char UUID) and `chipid` are AES-128-CBC encrypted with
    `bytes.fromhex(secretKey)` and IV `b"0000000000000000"`.
  * Auth (works in normal mode — pairing button NOT required):
      cmd 0 -> data = Base64(AES-CBC(key, IV, app_uuid))   # bare UUID string
      cmd 1 <- data = Base64(AES-CBC(key, IV, device_uuid))
      cmd 2 -> data = Base64(AES-CBC(key, IV, f"{app_uuid}_{device_uuid}"))
      cmd 3 <- 1-byte status (0x00 = authenticated)
  * Post-auth sensor commands (XOR-masked control frames on bbb0/bbb1):
      plaintext = bytes([flags, tsn]) + content
        flags = 0x02 (Source.APP=0, NeedResponse.TRUE=1)
        tsn   = 1..255 incrementing sequence byte
      ciphertext = bytes(b ^ key[i % 16] for i, b in enumerate(plaintext))
      0x0101 -> 0x0102: battery percentage (body[0], e.g. 0x64 = 100%)
      0x0110 -> 0x0111: live temperature & humidity (<hH: int16 LE temp_c*100,
                        uint16 LE humidity_pct*100; verified against LCD)
      0x0115 -> 0x0116: calibration offsets (6 bytes; set via 0x0108)
      0x0119 -> 0x011A: reporting config (11 bytes; temp 6B set via 0x0107)
"""
import argparse
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import uuid

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from bleak import BleakClient, BleakScanner

SVC = "0000aaaa-0000-1000-8000-00805f9b34fb"
TX = "0000bbb0-0000-1000-8000-00805f9b34fb"
RX = "0000bbb1-0000-1000-8000-00805f9b34fb"
OTA = [
    "0000bba0-0000-1000-8000-00805f9b34fb",
    "0000bba1-0000-1000-8000-00805f9b34fb",
    "0000bba2-0000-1000-8000-00805f9b34fb",
    "0000bba3-0000-1000-8000-00805f9b34fb",
]
IV = b"0000000000000000"

CMD_AUTH_REQ = 0x0000
CMD_AUTH_RESP = 0x0001
CMD_CONFIRM_REQ = 0x0002
CMD_CONFIRM_RESP = 0x0003
CMD_DEVINFO_REQ = 0x0009
CMD_DEVINFO_RESP = 0x000A

CMD_BATTERY_REQ = 0x0101
CMD_BATTERY_RESP = 0x0102
CMD_TEMP_HUM_REQ = 0x0110
CMD_TEMP_HUM_RESP = 0x0111
CMD_COMMON_RESP = 0xFFFF


def key_bytes(secret_key_hex: str) -> bytes:
    """Convert a 32-char hex secretKey (MD5 of device apikey) to 16 raw bytes."""
    raw = bytes.fromhex(secret_key_hex.strip())
    if len(raw) != 16:
        raise ValueError(f"secret_key must be 32 hex chars (16 bytes), got {len(raw)} bytes")
    return raw


def key_from_apikey(apikey: str) -> bytes:
    """Derive the 16-byte key from a plaintext device apikey string."""
    return hashlib.md5(apikey.encode("utf-8")).digest()


def aes_encrypt_b64(key: bytes, plaintext: str) -> str:
    ct = AES.new(key, AES.MODE_CBC, IV).encrypt(pad(plaintext.encode("utf-8"), 16))
    return base64.b64encode(ct).decode("ascii")


def aes_decrypt_b64(key: bytes, b64: str) -> str:
    pt = AES.new(key, AES.MODE_CBC, IV).decrypt(base64.b64decode(b64))
    return unpad(pt, 16).decode("utf-8")


def xor_mask(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % 16] for i, b in enumerate(data))


def frame(cmd: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", cmd, len(data)) + data


def parse_frame(buf: bytes):
    if len(buf) < 4:
        raise ValueError(f"short frame ({len(buf)} bytes)")
    cmd, ln = struct.unpack_from("<HH", buf, 0)
    return cmd, ln, buf[4 : 4 + ln]


def parse_device_info(payload: bytes, key: bytes = None):
    p = payload
    dl = p[0]
    deviceid = p[1 : 1 + dl].decode("ascii")
    o = 1 + dl
    al = p[o]
    enc_apikey = p[o + 1 : o + 1 + al].decode("ascii")
    o += 1 + al
    cl = p[o]
    enc_chipid = p[o + 1 : o + 1 + cl].decode("ascii")
    if key is not None:
        return deviceid, aes_decrypt_b64(key, enc_apikey), aes_decrypt_b64(key, enc_chipid)
    return deviceid, enc_apikey, enc_chipid


async def negotiate_mtu(client: BleakClient):
    try:
        if hasattr(client, "_backend") and hasattr(client._backend, "_acquire_mtu"):
            await client._backend._acquire_mtu()
    except Exception:
        pass


async def write_frame(client: BleakClient, pkt: bytes, char: str = TX):
    if len(pkt) <= 20:
        await client.write_gatt_char(char, pkt, response=False)
        return
    for i in range(0, len(pkt), 20):
        await client.write_gatt_char(char, pkt[i : i + 20], response=False)
        await asyncio.sleep(0.03)


class AirGuardSession:
    """Authenticated CoolKit BLE session for a single SNZB-02DR2 sensor."""

    def __init__(self, client: BleakClient, key: bytes):
        self.client = client
        self.key = key
        self._buf = bytearray()
        self._ev = asyncio.Event()
        self._tsn = 0

    def _on_notify(self, _, data: bytearray):
        self._buf.extend(bytes(data))
        self._ev.set()

    async def start(self):
        await negotiate_mtu(self.client)
        await self.client.start_notify(RX, self._on_notify)

    async def send_recv(self, pkt: bytes, timeout: float = 2.5) -> bytes:
        self._buf.clear()
        self._ev.clear()
        await write_frame(self.client, pkt)
        try:
            await asyncio.wait_for(self._ev.wait(), timeout=timeout)
            await asyncio.sleep(0.15)
        except asyncio.TimeoutError:
            return b""
        return bytes(self._buf)

    async def get_device_info(self):
        raw = await self.send_recv(frame(CMD_DEVINFO_REQ))
        cid, _, payload = parse_frame(raw)
        if cid != CMD_DEVINFO_RESP:
            raise RuntimeError(f"unexpected getDeviceInfo reply cmd=0x{cid:04x}")
        return parse_device_info(payload, self.key)

    async def authenticate(self, app_uuid: str = None):
        app_uuid = app_uuid or str(uuid.uuid4())
        r1 = await self.send_recv(frame(CMD_AUTH_REQ, aes_encrypt_b64(self.key, app_uuid).encode("ascii")), timeout=3.0)
        if not r1:
            raise RuntimeError("no cmd-1 auth reply")
        cid1, _, p1 = parse_frame(r1)
        if cid1 != CMD_AUTH_RESP:
            raise RuntimeError(f"unexpected auth reply cmd=0x{cid1:04x}")
        device_uuid = aes_decrypt_b64(self.key, p1.decode("ascii"))
        token = f"{app_uuid}_{device_uuid}"
        r3 = await self.send_recv(frame(CMD_CONFIRM_REQ, aes_encrypt_b64(self.key, token).encode("ascii")), timeout=3.0)
        if not r3:
            raise RuntimeError("no cmd-3 confirm reply")
        cid3, _, p3 = parse_frame(r3)
        if cid3 != CMD_CONFIRM_RESP or not p3 or p3[0] != 0:
            raise RuntimeError(f"auth confirm rejected: cmd=0x{cid3:04x} payload={p3.hex()}")
        return device_uuid

    def _next_tsn(self) -> int:
        self._tsn = 1 if self._tsn >= 255 else self._tsn + 1
        return self._tsn

    async def control_request(self, cmd: int, content: bytes = b"", need_response: bool = True, timeout: float = 2.0):
        flags = 0x02 if need_response else 0x00
        tsn = self._next_tsn()
        payload = xor_mask(bytes([flags, tsn]) + content, self.key)
        raw = await self.send_recv(frame(cmd, payload), timeout=timeout)
        if not raw:
            raise RuntimeError(f"no reply to control cmd=0x{cmd:04x}")
        rcmd, _, enc_body = parse_frame(raw)
        dec = xor_mask(enc_body, self.key)
        return rcmd, dec[0], dec[1], dec[2:]

    async def read_battery(self) -> int:
        rcmd, _, _, body = await self.control_request(CMD_BATTERY_REQ)
        if rcmd != CMD_BATTERY_RESP or len(body) < 1:
            raise RuntimeError(f"unexpected battery reply cmd=0x{rcmd:04x} body={body.hex()}")
        return body[0]

    async def read_temp_humidity_raw(self):
        rcmd, _, _, body = await self.control_request(CMD_TEMP_HUM_REQ)
        if rcmd != CMD_TEMP_HUM_RESP or len(body) < 4:
            raise RuntimeError(f"unexpected temp/hum reply cmd=0x{rcmd:04x} body={body.hex()}")
        raw_t, raw_rh = struct.unpack_from("<hH", body, 0)
        return raw_t, raw_rh

    async def read_temp_humidity(self):
        raw_t, raw_rh = await self.read_temp_humidity_raw()
        return round(raw_t / 100.0, 2), round(raw_rh / 100.0, 2)


async def poll_once(address: str, secret_key_hex: str):
    key = key_bytes(secret_key_hex)
    dev = await BleakScanner.find_device_by_address(address, timeout=15.0)
    if not dev:
        raise RuntimeError(f"device {address} not advertising")
    async with BleakClient(dev, timeout=20.0) as client:
        sess = AirGuardSession(client, key)
        await sess.start()
        await sess.authenticate()
        battery = await sess.read_battery()
        temp_c, rh = await sess.read_temp_humidity()
        return {
            "battery_pct": battery,
            "temperature_c": temp_c,
            "temperature_f": round(temp_c * 9.0 / 5.0 + 32.0, 2),
            "humidity_pct": rh,
        }


def _load_secret_key(args) -> str:
    if env := os.getenv("AIRGUARD_SECRET_KEY"):
        return env
    if args.key_file and args.device_id:
        data = json.loads(Path(args.key_file).read_text())
        entry = data[args.device_id]
        return entry["secretKey"] if isinstance(entry, dict) else entry
    raise SystemExit("Provide AIRGUARD_SECRET_KEY env var or --key-file + --device-id")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Poll a SONOFF SNZB-02DR2 over local CoolKit BLE")
    ap.add_argument("address", help="BLE MAC address")
    ap.add_argument("--key-file", help="Path to private JSON map of deviceid -> {secretKey: ...}")
    ap.add_argument("--device-id", help="Device ID key inside --key-file")
    ns = ap.parse_args()
    sk = _load_secret_key(ns)
    print(json.dumps(asyncio.run(poll_once(ns.address, sk)), indent=2))
