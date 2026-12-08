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
