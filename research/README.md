# research/ — CoolKit BLE tools for SONOFF SNZB-02DR2

Clean-room reimplementation of the eWeLink **CoolKit BLE** authentication and
post-auth sensor telemetry protocol, reconstructed from the public Android APK
and live-verified against SONOFF SNZB-02DR2 (AirGuard TH, UIID 7038) hardware.
See [../PROTOCOL.md](../PROTOCOL.md) for the full protocol derivation.

These scripts contain **no device secrets**: the BLE address and per-device
`secretKey` are supplied at runtime via environment variables or a private local
key file kept outside the repository.

## Files

| File | What it does |
| --- | --- |
| `coolkit_ble.py` | Working library and CLI. Implements `getDeviceInfo` decryption, full `cmd 0 -> 1 -> 2 -> 3` authentication (no pairing mode required), and XOR-masked post-auth control requests (`0x0101` battery, `0x0110` temperature/humidity). |
| `ckcrack.py` | Earlier pre-key-discovery test script (kept for history). |
| `ckfinal.py` | Earlier write-mode matrix script (kept for history). |
| `ckprobe.py` | Earlier post-auth notify listener (kept for history). |

## Requirements

A Python venv with `bleak` and `pycryptodome`, e.g.:
`~/Source/airguard-monitor/.venv/bin/python`.

## Usage

Supply the device's 32-hex-char `secretKey` (`MD5(device_apikey)`) via
`AIRGUARD_SECRET_KEY` or a private mode-600 JSON file:

```bash
cd research
~/Source/airguard-monitor/.venv/bin/python coolkit_ble.py <BLE-ADDRESS> \
  --key-file ~/.config/airguard-monitor/device_keys.json \
  --device-id <DEVICE-ID>
```

### Verified protocol summary

1. Negotiate ATT MTU 247 and subscribe to `0000bbb1`.
2. Authenticate on `0000bbb0` using `key = bytes.fromhex(secretKey)` and
   `iv = b"0000000000000000"` (write frames > 20 bytes in 20-byte chunks with
   `response=False`):
   - `cmd 0`: Base64 AES-128-CBC/PKCS7 of a bare UUID string (`app_uuid`).
   - `cmd 1`: device returns Base64 AES-128-CBC/PKCS7 of `device_uuid`.
   - `cmd 2`: Base64 AES-128-CBC/PKCS7 of `f"{app_uuid}_{device_uuid}"`.
   - `cmd 3`: device returns `0x00` on success.
   No pairing button press is required once `secretKey` is known.
3. Send XOR-masked control frames (`<u16 LE cmd><u16 LE len><xor([0x02, tsn, ...], key)>`):
   - `0x0101` -> `0x0102`: battery percentage (`body[0]`).
   - `0x0110` -> `0x0111`: live temperature & humidity (`<HH`, 2x uint16 LE;
     `raw_rh / 100.0` is %RH, `raw_temp` bit/offset check against physical LCD
     in progress).
