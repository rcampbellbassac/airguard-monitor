# research/ — CoolKit BLE reverse-engineering tools

Clean-room reimplementation of the eWeLink **CoolKit BLE** control/auth protocol,
reconstructed from the public Android APK and live-verified against a factory-fresh
SONOFF SNZB-02DR2. No vendor app, no cloud. See [../PROTOCOL.md](../PROTOCOL.md)
("Live BLE verification (2026-12-07)") for the derivation.

These scripts contain **no device secrets**: the BLE address is a command-line
argument and the `apikey` is read live from the device over BLE (`getDeviceInfo`).

## Files

| File | What it does |
| --- | --- |
| `coolkit_ble.py` | The library. Framing, AES/Base64 crypto, `getDeviceInfo` parse, `connect_and_auth()`, `try_keys()` for the device_code. Importable + runnable. |
| `ckcrack.py` | **Primary next step.** Retry-loops auth with a FIXED `app_uuid`, then tries to crack the cmd-1 `device_code` key, listens for a measurement push, and attempts confirmAuth (cmd 2). |
| `ckfinal.py` | The write-mode matrix that first proved auth works (single vs fragmented, resp vs no-resp). Kept for reference. |
| `ckprobe.py` | Subscribes to every notify characteristic and watches for spontaneous data after auth. |

## Requirements

A Python venv with `bleak` and `pycryptodome`. The repo's `.venv` has them:
`~/Source/airguard-monitor/.venv/bin/python`.

## How to run (the device must be in PAIRING MODE)

```bash
cd research
PYTHONPATH=. ~/Source/airguard-monitor/.venv/bin/python ckcrack.py <BLE-ADDRESS>
```

### The write recipe that works (empirically determined — all required)

1. Device in **pairing mode** (rear button; short window, retry in a loop).
2. ATT **MTU negotiated to 247** before writing (`coolkit_ble.negotiate_mtu`).
3. Auth frame written to `bbb0` in **20-byte fragments, write-without-response**.

`getDeviceInfo` (cmd 9) works without pairing mode or MTU negotiation; auth (cmd 0)
needs all three. Timing matters: the pairing window expires quickly and auth only
succeeded on fresh connection attempts made right after the button press, so
`ckcrack.py` retries.

## Open problems

1. **device_code key** — the cmd-1 reply didn't decrypt with `MD5(apikey)`. Capture
   one with the fixed `app_uuid` (ckcrack already pins it) and extend `try_keys()`.
   Suspect it folds in `app_uuid` or an `app_secret_code`.
2. **Measurement opcode** — not in the base protocol (all 8 commands are
   provisioning/info). Owner reports the eWeLink app shows live T/H over BLE, so
   after a completed auth the device likely pushes on a notify char or answers a
   UIID-7038-specific opcode. Probe after auth.
