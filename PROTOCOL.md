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
