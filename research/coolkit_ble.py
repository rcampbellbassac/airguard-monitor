#!/usr/bin/env python3
"""
CoolKit (eWeLink) BLE protocol — clean-room reimplementation.

Reconstructed ENTIRELY from the public eWeLink Android APK (Hermes bundle
`index.android.bundle` + classes5.dex), with NO vendor app and NO cloud, and
LIVE-VERIFIED against a factory-fresh SONOFF SNZB-02DR2 on the owner's own
hardware. See ../PROTOCOL.md for the full derivation.

PROVEN (device replied cmd_id 1 to our cmd_id 0):
  * GATT: service aaaa, write char bbb0, notify char bbb1.
  * Frame: <u16 LE cmd_id><u16 LE data_len><data bytes>
  * getDeviceInfo (cmd 9, no data) is UNAUTHENTICATED and returns
      [1B len][deviceid][1B len][apikey][1B len][chipid]   (strings)
  * Auth (cmd 0): data = Base64( AES-128-CBC/PKCS7(
        plaintext = {"app_uuid":<uuid>,"device_uuid":""},
        key = MD5(apikey_string)  (16 raw bytes),
        iv  = b"0000000000000000"  (the 16 ASCII chars '0')) )
    Device replies cmd_id 1 with a Base64 `device_code` (48 bytes ciphertext).
  * THE WRITE RECIPE MATTERS: negotiate MTU 247, then write the frame in
    20-byte fragments with response=False. Single-write (even at MTU 247) and
    fragmented writes at MTU 23 did NOT get a reply. Pairing mode must be ON.

OPEN:
  * device_code does NOT decrypt to JSON with MD5(apikey). Key likely folds in
    the session app_uuid or a server/app_secret_code value — see try_keys().
  * The temperature/humidity opcode is NOT in the base protocol; it ships in
    the per-UIID (7038) dynamic bundle. Owner states the eWeLink app reads T/H
    over BLE, so the device either PUSHES on a notify char after auth, or
    answers a specific device-specific opcode. Probe after a successful auth.
"""
import asyncio, struct, json, hashlib, uuid, base64
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from bleak import BleakClient, BleakScanner

SVC = "0000aaaa-0000-1000-8000-00805f9b34fb"
TX  = "0000bbb0-0000-1000-8000-00805f9b34fb"   # control write
RX  = "0000bbb1-0000-1000-8000-00805f9b34fb"   # control notify
OTA = ["0000bba0-0000-1000-8000-00805f9b34fb", "0000bba1-0000-1000-8000-00805f9b34fb",
       "0000bba2-0000-1000-8000-00805f9b34fb", "0000bba3-0000-1000-8000-00805f9b34fb"]
IV  = b"0000000000000000"

CMD = {  # request cmd_id -> (name, response cmd_id)
    0:("blueToothAuth",1), 2:("blueToothConfirmAuth",3), 4:("scanWifiEnd",5),
    7:("connectWifi",8), 9:("getDeviceInfo",10), 11:("postNetInfo",12),
    13:("connectWifiV2",14), 15:("getDeviceConnectIp",16),
}

md5 = lambda b: hashlib.md5(b).digest()

def key_of(apikey: str) -> bytes:
    return md5(apikey.encode())            # 16 raw bytes == CryptoJS Hex.parse(MD5(apikey).toString())

def encode_crypt(apikey: str, plaintext: str) -> str:
    return base64.b64encode(
        AES.new(key_of(apikey), AES.MODE_CBC, IV).encrypt(pad(plaintext.encode(), 16))).decode()

def decode_crypt(apikey: str, b64: str) -> str:
    return unpad(AES.new(key_of(apikey), AES.MODE_CBC, IV).decrypt(base64.b64decode(b64)), 16).decode()

def frame(cmd: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", cmd, len(data)) + data

def parse_frame(b: bytes):
    cmd, ln = struct.unpack_from("<HH", b, 0)
    return cmd, ln, b[4:4+ln]

def parse_device_info(payload: bytes):
    p = payload; dl = p[0]; deviceid = p[1:1+dl].decode(); o = 1+dl
    al = p[o]; apikey = p[o+1:o+1+al].decode(); o += 1+al
    cl = p[o]; chipid = p[o+1:o+1+cl].decode()
    return deviceid, apikey, chipid

async def negotiate_mtu(client: BleakClient):
    try:
        if hasattr(client, "_backend") and hasattr(client._backend, "_acquire_mtu"):
            await client._backend._acquire_mtu()
    except Exception:
        pass

async def write_frame(client: BleakClient, pkt: bytes):
    # fragmented 20-byte write-without-response is the recipe the device accepts
    for i in range(0, len(pkt), 20):
        await client.write_gatt_char(TX, pkt[i:i+20], response=False)
        await asyncio.sleep(0.03)

def try_keys(apikey, deviceid, app_uuid, device_code_b64):
    """Candidate keys for the cmd-1 device_code. Returns list of (label, iv, plaintext)."""
    ct = base64.b64decode(device_code_b64)
    akdec = base64.b64decode(apikey) if len(apikey) % 4 == 0 else b""
    cands = {
        "MD5(apikey)":           md5(apikey.encode()),
        "MD5(app_uuid)":         md5(app_uuid.encode()),
        "MD5(apikey+app_uuid)":  md5((apikey+app_uuid).encode()),
        "MD5(app_uuid+apikey)":  md5((app_uuid+apikey).encode()),
        "MD5(deviceid)":         md5(deviceid.encode()),
        "MD5(apikey+deviceid)":  md5((apikey+deviceid).encode()),
        "MD5(apikey_decoded)":   md5(akdec) if akdec else b"",
        "apikey_decoded[:16]":   akdec[:16] if len(akdec) >= 16 else b"",
    }
    hits = []
    for label, key in cands.items():
        if len(key) != 16:
            continue
        for ivn, iv in (("ascii0", IV), ("zero", bytes(16))):
            pt = AES.new(key, AES.MODE_CBC, iv).decrypt(ct)
            try:
                hits.append((label, ivn, unpad(pt, 16).decode("utf-8")))
            except Exception:
                pass
    return hits

async def connect_and_auth(address: str, app_uuid: str = None, device_uuid: str = ""):
    """Returns (client, deviceid, apikey, device_code_b64) on success; raises on failure.
    Device must be in PAIRING MODE. Keep the returned client open to probe further."""
    app_uuid = app_uuid or str(uuid.uuid4())
    dev = await BleakScanner.find_device_by_address(address, timeout=15.0)
    if not dev:
        raise RuntimeError("device not advertising")
    client = BleakClient(dev, timeout=20.0)
    await client.connect()
    await negotiate_mtu(client)
    got = bytearray()
    def cb(_, d): got.extend(bytes(d))
    await client.start_notify(RX, cb)
    # getDeviceInfo
    got.clear(); await write_frame(client, frame(9)); await asyncio.sleep(2.0)
    _, _, payload = parse_frame(bytes(got))
    deviceid, apikey, chipid = parse_device_info(payload)
    # auth
    pt = json.dumps({"app_uuid": app_uuid, "device_uuid": device_uuid}, separators=(",", ":"))
    got.clear(); await write_frame(client, frame(0, encode_crypt(apikey, pt).encode("ascii")))
    await asyncio.sleep(3.0)
    if not got:
        await client.disconnect()
        raise RuntimeError("no auth reply (need pairing mode + MTU247 + fragmented writes)")
    cid, ln, dc = parse_frame(bytes(got))
    if cid != 1:
        await client.disconnect()
        raise RuntimeError(f"unexpected auth reply cmd_id={cid}")
    return client, deviceid, apikey, dc.decode("ascii", "replace")

if __name__ == "__main__":
    import sys
    async def main(addr):
        app_uuid = "12345678-1234-1234-1234-1234567890ab"
        client, did, apikey, dc = await connect_and_auth(addr, app_uuid=app_uuid)
        print(f"AUTH OK  deviceid={did}  device_code={dc}")
        for label, ivn, txt in try_keys(apikey, did, app_uuid, dc):
            print(f"  device_code decrypted  key={label} iv={ivn}: {txt!r}")
        await client.disconnect()
    asyncio.run(main(sys.argv[1]))
