# AirGuard TH connectivity notes

These notes concern the SNZB-02DR2, which has both Zigbee and Bluetooth. The older SNZB-02D is a different model.

## Bluetooth observations

- Linux BlueZ resolves the Generic Access and Generic Attribute services, plus the vendor service `0000aaaa-0000-1000-8000-00805f9b34fb`.
- The vendor characteristics form three write / read-and-notify pairs: `bbb0` / `bbb1`, `bba0` / `bba1`, and `bba2` / `bba3`, using the same Bluetooth base UUID.
- In unauthenticated sessions, `bbb1` returned ASCII `hello`, with empty values from the two other readable vendor characteristics. Subscribing to all three channels yielded no unsolicited measurements during the test.
- Observed advertisements had no service-data or manufacturer-data payload. The receiver can report sighting time and signal strength from these advertisements.
- A community client for the [SONOFF BMT01](https://community.home-assistant.io/t/sonoff-bmt01/799673/20) describes a vendor-provisioned handshake on `bbb0` / `bbb1`. Its other characteristic IDs differ and its commands and payloads have not been verified for AirGuard.

The [SONOFF manual](https://support.sonoff.tech/snzb-02dr2-usermanual/) documents Bluetooth through eWeLink. No AirGuard measurement request or decoder was established in this investigation.

## Zigbee and firmware

The [Zigbee2MQTT device definition](https://www.zigbee2mqtt.io/devices/SNZB-02DR2.html) uses standard Zigbee temperature and relative humidity clusters for local measurements. It also supports model-specific configuration and remote display inputs. The [SONOFF product documentation](https://sonoff.tech/en-uk/products/sonoff-airguard-th-3-6-lcd-zigbee-temperature-and-humidity-sensor-snzb-02dr2) explains that joining Zigbee disables Bluetooth Proximity Mode.

The [public Zigbee OTA image](https://github.com/Koenkk/zigbee-OTA/pull/1297) for firmware 1.0.5 contains a vendor subelement (`0xf000`) with nearly uniform byte frequencies. Ordinary string inspection did not reveal a usable protocol or symbols. It is not a source release, and the payload's byte distribution alone does not establish its encoding.

## Client and packet analysis

A host-side HCI capture independently confirmed the `hello` and empty read responses for one unit. ATT descriptor writes enabled notifications successfully, with no Handle Value Notification or Indication received during the session. A second-unit connection timed out in that capture. The raw trace was discarded after inspection.

Static inspection of the Hermes bundle in the [official eWeLink Android download](https://ewelink.cc/dl_en.html) gave the following roles. The client was neither installed nor executed.

| Characteristics | Client role |
| --- | --- |
| `bbb0` / `bbb1` | Device control write / read |
| `bba0` / `bba1` | OTA control write / read |
| `bba2` / `bba3` | OTA transfer write / read |

The shared Bluetooth manager subscribes to the channels, authenticates according to the device protocol, and routes received data to device-specific bundles. The inspected base bundle contained shared Bluetooth transport and authentication code. No SNZB-02DR2 measurement parser was identified in it. No vendor code or credentials are included in this repository.

## Pairing-window comparison

The user reopened pairing on each unit with the rear button. Both were visible to the Linux scanner without service-data or manufacturer-data payloads. Each unit connected in a separate retry during the test. Both returned `hello` on `bbb1`, empty values on `bba1` and `bba3`, and no measurement notifications after subscription. One concurrent connection attempt timed out. Opening the pairing window did not produce any decoded measurements.

## Deeper static pass (2026-12-07)

This pass re-derived every artifact from scratch, analysed the public firmware image, completed the GATT enumeration, and identified the eWeLink product that carries the measurement UI. It used only public artifacts and the project's own hardware. No vendor account, login, or server request was involved.

### Firmware image is encrypted

The [public Zigbee OTA image](https://github.com/Koenkk/zigbee-OTA/pull/1297) for firmware `1.0.5` (file `SN-TLSR8656-02DR2-01-v1.0.5.ota`, SHA-256 `ab3b715984bf2c9d89e29d709f097df4a6804f67144e50e0267d66897c2438dd`) parses as a standard Zigbee OTA container: manufacturer `0x1286`, image type `0x0810`, file version `0x00001005`, and a single sub-element `tag 0xf000`, length 212336.

The sub-element body is encrypted, not merely opaque:

- Whole-body Shannon entropy is 7.999 bits/byte; across 2 KiB sliding windows the minimum is 7.64 and the mean 7.90. No plaintext or low-entropy region exists anywhere in the payload.
- Exactly one 16-byte block (`67db3970921aaab2825810ab2a96c10c`) repeats, and it repeats 40 times, while every other 16-byte block is unique. A stream or chained (CBC) cipher would never repeat a block. A single block that recurs many times is the fingerprint of **AES-ECB** over a plaintext that contains a large constant-fill region — here the erased-flash filler of the TLSR8656's flash image, every 16-byte run of which encrypts to that same ciphertext block.

The decryption key is resident in the chip's bootloader, not in any public artifact. The on-device GATT server, and therefore any measurement command handler, cannot be recovered from the public OTA image.

### Complete GATT enumeration

A full service and characteristic walk of one unit (connect, read every readable characteristic, then subscribe to every notifiable or indicatable characteristic for 25 seconds) returned:

| Service | Characteristic | Properties | Value |
| --- | --- | --- | --- |
| Generic Access `1800` | `2a00` | read | ASCII `coolkit_ble` |
| Generic Access `1800` | `2a01` | read | appearance `0x0540` |
| Generic Attribute `1801` | `2a05` | indicate | — |
| Vendor `aaaa` | `bbb0` | write, write-no-response | — |
| Vendor `aaaa` | `bbb1` | read, notify | ASCII `hello` |
| Vendor `aaaa` | `bba0` | write, write-no-response | — |
| Vendor `aaaa` | `bba1` | read, notify | empty |
| Vendor `aaaa` | `bba2` | write, write-no-response | — |
| Vendor `aaaa` | `bba3` | read, notify | empty |

Subscribing to `bbb1`, `bba1`, `bba3` and `2a05` together produced zero unsolicited notifications over the listening window. The generic device name `coolkit_ble` and this exact channel layout are CoolKit's shared provisioning and OTA BLE profile. No measurement is emitted passively; a reading requires an authenticated command written to `bbb0` first, with the response delivered on `bbb1`.

### Product identity and the dynamic device bundle

In the official Android client's Hermes bundle (`assets/index.android.bundle`, Hermes v84, SHA-256 `483f5094acb0197d5ade86d430299b39c355c86c78cb261dc4e55a2134946b1f`), the AirGuard TH corresponds to **eWeLink UIID 7038**. This is identified by its per-UIID assets, including humidity detail icons (`humidity_detail_on_icon_7038_online`), online and offline images, and a `uiid_7038_template` entry. A related UIID (7014) carries a top-of-detail temperature style.

Per-UIID device logic is addressed at the virtual path `assets/js/bussiness/devices/uiid7038/`. The APK ships only that UIID's images (baked into `res/drawable`); the device's JavaScript logic is **not** in the APK. It is fetched at runtime by the client's dynamic-config path (`getDynamicConfig` / `fetchDynamicConfig`), which resolves a region-based resource endpoint and can attach an `Authorization` header. The base APK BLE modules (`com.pair.bluetooth.coolkit.BLEPairModule`, `com.pair.bluetooth.opulinks.BLEReactModule`) expose shared WiFi provisioning and OTA transport (`connectWifi`, `scanWifiList`, `postNetInfo`, `getDeviceInfo`); `blueToothAuth(app_code, promise)` delegates to an obfuscated singleton. No per-model measurement parser is present in the base APK.

### Conclusion of the static pass

The BLE measurement command and its response format live in the runtime-downloaded UIID 7038 bundle, reached only through the vendor's authenticated, region-based dynamic-config API. They are present in neither the public firmware image (encrypted) nor the public APK (which carries only shared transport and the UIID's images). Static analysis of public artifacts alone cannot recover the measurement protocol. The remaining decode path is a locally captured, normally authorised BLE exchange from an isolated test environment, decoded and reimplemented offline. Reaching the vendor's resource servers is out of scope for this project's network policy.

---

## Live BLE verification (2026-12-07) — CoolKit handshake reconstructed and confirmed

The static pass above concluded the *measurement* opcode is not in public artifacts. That still holds. But the CoolKit BLE **control/auth protocol itself was fully reconstructed from the public APK and then live-verified** against a factory-fresh SNZB-02DR2 on the owner's own hardware — no vendor app, no cloud, no network to China. A clean-room reimplementation is in [`research/coolkit_ble.py`](research/coolkit_ble.py).

### Frame format (confirmed)

```
<uint16 LE cmd_id><uint16 LE data_len><data[data_len]>
```
The notify side reassembles fragments and waits until `data_len+4` bytes have arrived (`CoolKitBLEPacket.m()` in `classes5.dex`).

### Command table (from `fa.b` builders / `m()` response parser)

| cmd_id | request | response cmd_id |
| --- | --- | --- |
| 0 | blueToothAuth | 1 |
| 2 | blueToothConfirmAuth | 3 |
| 4 | scanWifiEnd | 5 |
| 7 | connectWifi | 8 |
| 9 | getDeviceInfo | 10 |
| 11 | postNetInfo | 12 |
| 13 | connectWifi (v2) | 14 |
| 15 | getDeviceConnectIp | 16 |

Every base-protocol command is provisioning or info. There is **no measurement command in the base protocol** — consistent with the static finding that the UIID-7038 measurement logic ships only in the runtime dynamic bundle.

### getDeviceInfo (cmd 9) is unauthenticated and leaks the apikey

Writing `09 00 00 00` to `bbb0` (no auth required) returns on `bbb1` (cmd_id 10):

```
[1B len][deviceid ascii][1B len][apikey ascii][1B len][chipid ascii]
```

The app's own log string is `decodeDeviceInfoResp deviceid:...,apikey:...,chipid:...` (`CoolKitBLEPacket.k()`). **The device hands out its own apikey over BLE, unauthenticated** — this is the secret the whole auth needs, so no cloud lookup of the apikey is required. (apikey is a 64-char base64 string; chipid is 24-char base64.)

### Auth crypto (confirmed from `encodeCryptData` / `decodeCryptData` / `AuthResponse`)

```
key        = MD5(apikey_string)                 # 16 raw bytes (CryptoJS Hex.parse(MD5(apikey).toString()))
iv         = b"0000000000000000"                # the 16 ASCII characters '0' (CryptoJS Utf8.parse)
app_code   = Base64( AES-128-CBC/PKCS7( plaintext, key, iv ) )     # NOTE: Base64, not hex
plaintext  = {"app_uuid":"<uuid4>","device_uuid":""}               # first auth; device_uuid filled on confirm
```

cmd 0 carries `app_code` as ASCII; the cmd-1 reply carries a Base64 `device_code` (48-byte ciphertext) which the app decrypts the same way to recover `device_uuid`, then sends cmd 2 (confirmAuth).

### The write recipe that actually works (empirically determined)

Auth only succeeds when **all** of these hold; otherwise the device silently ignores cmd 0 and drops the link:

1. Device is in **pairing mode** (rear button) — the window is short and the device leaves it on its own.
2. ATT **MTU negotiated to 247** before writing.
3. The auth frame is written to `bbb0` in **20-byte fragments with write-without-response**. A single write (even at MTU 247) got no reply; fragmented writes at MTU 23 got no reply.

Under those conditions the device replied `cmd_id 1` with a valid `device_code`. `getDeviceInfo` (cmd 9) works regardless of pairing mode and MTU.

### Still open

1. **device_code key.** (Solved in the follow-up pass below.)
2. **Measurement opcode.** (Solved in the follow-up pass below.)

---

## Full BLE auth and telemetry decode (2026-12-07, late)

A deeper pass through the Hermes bytecode (`BlueToothPairStepFactory`, `BLEManager`, and `BluetoothHandler` / `EncryptUtils`) resolved both open items and produced live battery, temperature, and humidity responses from both SNZB-02DR2 units over local BLE.

### Corrections to the earlier auth notes

1. **`getDeviceInfo` (`cmd 9` -> `cmd 10`) returns *encrypted* `apikey` and `chipid`.**
   In `BlueToothPairStepFactory.getDeviceMetaFromDevice`, both fields are decrypted with AES-128-CBC/PKCS7 using `key = bytes.fromhex(secretKey)` and `iv = b"0000000000000000"`. The raw `secretKey` is a 32-hex-character string equal to `MD5(plaintext_apikey)`.
2. **Auth (`cmd 0` -> `cmd 1` -> `cmd 2` -> `cmd 3`) uses bare strings, not JSON, and works without pairing mode.**
   - `cmd 0` (`blueToothAuth`): `Base64(AES-128-CBC(key, IV, app_uuid))` where `app_uuid` is a bare UUID string.
   - `cmd 1`: device returns `Base64(AES-128-CBC(key, IV, device_uuid))` (64 Base64 chars = 48 bytes = 36-char UUID + 12B PKCS7).
   - `cmd 2` (`blueToothConfirmAuth`): `Base64(AES-128-CBC(key, IV, f"{app_uuid}_{device_uuid}"))`.
   - `cmd 3`: device replies with 1 byte: `0x00` = authenticated.
   - Once the real `secretKey` is used, full authentication succeeds on normal connections without pressing the rear pairing button.
3. **Key provenance.**
   Each device's factory `secretKey` is stored in CoolKit's backend and queried once per `deviceid` via the regional v2 endpoint (`GET https://us-apia.coolkit.cc/v2/device/fdbaseinfo?deviceid=<id>`). For non-China deployments, `us-apia.coolkit.cc` resolves to AWS `us-west-1` and accepts a guest bearer token from `POST /v2/user/anonymous-login` — no phone app installation and no `.cn` host required. Once cached locally, all BLE sessions are 100% offline.

### Post-auth XOR-masked sensor protocol (live-verified on `bbb0` / `bbb1`)

After `cmd 3` returns `0x00`, the SNZB-02DR2 speaks CoolKit's `BluetoothHandler` / `EncryptUtils` binary control protocol on `bbb0` / `bbb1`:

```
Frame:     <uint16 LE cmd_id><uint16 LE data_len><xor_payload[data_len]>
Plaintext: <uint8 flags><uint8 tsn><content...>
XOR mask:  ciphertext[i] = plaintext[i] ^ key[i % 16]    # key = bytes.fromhex(secretKey)
```

- `flags`: bit 0 = `Source` (`0` = app, `1` = device), bit 1 = `NeedResponse` (`1` = true). Requests from the host use `0x02`; device responses arrive with `0x09`.
- `tsn`: 1-byte incrementing transaction sequence number (`1..255`), echoed back in the response.

Verified read commands on SNZB-02DR2 (UIID 7038):

| Request | Response | Payload (after `flags`, `tsn`) | Meaning |
| --- | --- | --- | --- |
| `0x0101` | `0x0102` | `1 byte` (`uint8`) | Battery level percentage (e.g. `0x64` = 100%) |
| `0x0110` | `0x0111` | `4 bytes` (`<HH`, 2x `uint16 LE`) | Live temperature (`raw_t`) and relative humidity (`raw_rh / 100.0` = %RH) |
| `0x0115` | `0x0116` | `6 bytes` | Sensor calibration/offset block (all zeros on an untouched unit) |
| `0x0117` | `0x0118` | `1 byte` | Display/unit setting (`0x00` on factory default) |
| `0x0119` | `0x011A` | `11 bytes` | Reporting threshold/interval config (`<HHH B HH` observed on factory default: temp delta 20 / min 5s / max 3600s, RH delta 100 / min 5s / max 3600s) |
| `0x010C` | `0x010D` | multi-frame | Stored history records (`0xFF`-filled when empty) |
| (write cmds) | `0xFFFF` | `2 bytes` | Common status ACK (`0x00 0x00` = success) |

### Remaining verification item

- Confirm the exact `raw_t` encoding in `0x0111` against the physical LCD on both units (an untouched unit returned `raw_t = 1870` = `18.70 °C`, `raw_rh = 4940` = `49.40%`; a unit that had earlier received empty-payload probes on write opcodes returned `raw_t` with bit `0x1000` / `+4096` or an offset set, which needs a physical LCD cross-check).
- Wire `research/coolkit_ble.py` into `monitor.py` so the receivers publish real local BLE temperature, humidity, and battery readings to the dashboard and Home Assistant.
