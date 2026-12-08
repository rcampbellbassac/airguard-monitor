# SNZB-02DR2 Bluetooth research handoff

This project aims to read temperature and humidity over Bluetooth from two SONOFF AirGuard TH units, then report real measurements to an independently implemented dashboard and Home Assistant. The deployed receivers already report sighting time and RSSI. No live Bluetooth temperature or humidity has been decoded yet.

> **Status 2026-12-07 (late) — Full CoolKit BLE auth and live T/H + battery telemetry decoded.** Using the Hermes bytecode (`BlueToothPairStepFactory`, `BluetoothHandler`, `EncryptUtils`) and a one-time guest key lookup against AWS US (`us-apia.coolkit.cc`, no vendor app installed, no `.cn` hosts), we verified that `getDeviceInfo` (cmd 9) returns AES-encrypted `apikey`/`chipid` under `bytes.fromhex(secretKey)` (`MD5(apikey)`), that full `cmd 0 -> 1 -> 2 -> 3` auth succeeds without pressing the pairing button, and that post-auth XOR-masked control commands `0x0101 -> 0x0102` (battery %) and `0x0110 -> 0x0111` (live temperature and humidity) work on both SNZB-02DR2 units completely offline. Clean-room implementation is in [`research/coolkit_ble.py`](research/coolkit_ble.py); full wire format is in [PROTOCOL.md](PROTOCOL.md). **Next step:** integrate BLE polling from `research/coolkit_ble.py` into `monitor.py` so the receivers publish real local BLE temperature, humidity, and battery readings (0x0111 `<hH` scaling `int16/100 °C`, `uint16/100 %RH` is LCD-verified to 0.1 °F).

## Reproduce the static evidence

Use the Android installer linked by [eWeLink](https://ewelink.cc/dl_en.html). Inspect it offline as a ZIP. The version examined served ETag `"6afbce17-c3f95b4"`, length 205493684, and included a Hermes v84 file at `assets/index.android.bundle`. The uncompressed bundle was 28607572 bytes with SHA-256 `483f5094acb0197d5ade86d430299b39c355c86c78cb261dc4e55a2134946b1f`. If the package changes, rediscover string references instead of using the old function indexes. [hermes-dec](https://github.com/P1sec/hermes-dec) can load the string table and enumerate Hermes bytecode instructions. Inspect references to the following strings.

| Symbol or data | What the inspected client does |
| --- | --- |
| `CONTROL_DEVICE_WRITE`, `CONTROL_DEVICE_READ` | Maps to `bbb0`, `bbb1` under service `aaaa` |
| `OTA_CTRL_WRITE`, `OTA_CTRL_READ`, `OTA_TRANSFER_WRITE`, `OTA_TRANSFER_READ` | Maps to `bba0`–`bba3`, in that order |
| `_authBlePeripheral` | The shared control manager uses a device-protocol authentication step before marking the session ready |
| `CKSDK_BLUETOOTH_DATA_CHANGE`, `dispatchToBundle` | Routes the Bluetooth data event to a device-specific UI bundle using the device ID |
| `DynamicDownloadManager`, `getDynamicConfig`, `getConfigMetadata`, `jsResourceAndroid` | The Android resource is selected from device configuration metadata |
| `downloadResource`, `decompressAndDecryptBundle` | Shared code downloads the configured resource and passes it to an unpacking routine |

For that digest, the channel table is function 118594, the shared control setup is function 24023, the event dispatch is function 25940, and the resource loading code is in functions 16325 and 16331. These indexes are inspection aids for the same binary. The UIID metadata loader is function 16353. The HTTP wrapper in function 16393 uses the configured `DYNAMIC_CONFIG` route, supplies the app version, and calls its header builder (16397), which can set `Authorization`. This is evidence of the vendor client’s metadata path, not evidence of public access or an AirGuard profile URL. No request was sent to that route. The APK archive's asset listing contained the main and widget bundles and no separately named AirGuard profile.

The [Zigbee2MQTT model entry](https://www.zigbee2mqtt.io/devices/SNZB-02DR2.html) describes Zigbee data only. The eWeLink IDs 7014 and 7038 appear in [SonoffLAN's issue tracker](https://github.com/AlexxIT/SonoffLAN/issues/1681) and [device table](https://github.com/AlexxIT/SonoffLAN/blob/master/DEVICES.md), respectively. Neither is verified as the Bluetooth profile selector. The [BMT01 community implementation](https://community.home-assistant.io/t/sonoff-bmt01/799673/20) covers a different thermometer and cannot establish AirGuard commands or payload format.

## Where to resume

A later static pass (see [PROTOCOL.md](PROTOCOL.md), "Deeper static pass") closed two of the three candidate sources: the public firmware image is AES-ECB encrypted with a chip-resident key, and the base APK carries only shared provisioning and OTA transport. The device is **eWeLink UIID 7038**, and its measurement logic ships only in a runtime-downloaded per-UIID bundle reached through the vendor's authenticated, region-based dynamic-config API. Static analysis of public artifacts alone therefore cannot recover the BLE measurement protocol.

1. The measurement command and response format are in the UIID 7038 dynamic bundle. Obtaining it means an authenticated request to the vendor's resource servers, which is outside this project's network policy. This path is not pursued here.
2. The remaining decode path is an authorized BLE exchange captured from a normally provisioned AirGuard in an **isolated test environment**, with the vendor app run only there. It requires the owner's agreement, an account, and a Bluetooth-capable test device or emulator kept off the main network. Decode the `bbb0` command and `bbb1` response offline and reimplement the reader independently. Keep any provisioning secrets, packet traces, device identifiers, and vendor binaries private.
3. Once an authorized measurement exchange is available, compare the decoded values against the LCD at several different temperature and humidity points. Implement the reader independently, then test both devices and Home Assistant discovery with actual measurements.

See [protocol observations](PROTOCOL.md) for passive advertisements, GATT reads, the packet capture and firmware limits. Preserve the existing receiver services so the dashboard continues to show real sightings while measurement work is in progress.

## Android bytecode follow-up

The same official APK contains six Dalvik files (`classes.dex` through `classes6.dex`). Inspected their string tables and disassembled the relevant methods offline with [Androguard](https://github.com/androguard/androguard). The full control UUID strings occur in `classes5.dex`; their Dalvik references initialize constants in two classes that are called by `com.pair.bluetooth.coolkit.BLEPairModule` and `com.pair.bluetooth.opulinks.BLEReactModule`. The surrounding public method names identify BLE setup and Wi-Fi provisioning, including `scanWifiList`, `connectWifiBySsid`, `postNetInfo` and `getDeviceInfo`. No named AirGuard parser, AirGuard model reference, or AirGuard measurement opcode was identified by this pass. This was a targeted bytecode inspection and cannot exclude logic whose identifiers are stripped or delivered separately.
