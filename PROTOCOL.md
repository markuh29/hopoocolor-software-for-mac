# HPCS-320 serial protocol (reconstructed)

Source: static analysis of `OHSP.exe` v1.50 (build 2021-09-29, MFC/VC2005, 32-bit), from `OHSP_Setup1.50-320-210929.exe`. Addresses below refer to that binary.

## Verified on hardware (2026-11-17, HPCS-320B, fw 1381)
- Device must be in **COM mode** (not U-disk mode). It enumerates as "HOPOOCOLOR HPCS32X Mass Storage", 0483:5741, pure CDC-ACM.
- It speaks **legacy framing at legacy address `0x32`**. It answers neither `0x8C`/`0x25` nor framed `FA` (a sweep over all addresses found only `0x32`).
- Identify `32 00` → `32 00 "HPCS-320B\0" 94 98 34 13` (16 bytes).
- `05`, `0E 01`, `03` (`p[1]==1` = ready), `13`, `25` all work as described below.
- **`0E 02` starts the device's continuous "Multi" mode** (not "fixed integration" as OHSP.exe calls it). The device then measures by itself, about 2 results/s, and `13` always returns the newest one. `0E 01` gives exactly one result. Each start beeps, reading does not.
- Status `03` reply byte `p[3]` = running mode: 0 idle, 1 single, 2 Multi. This is also set when Multi is started from the device menu. `25` ends Multi.
- The app uses this to avoid beeping: constant/auto-stable runs send `0E 02` once and then only read `13`. On stop the app sends `25`, but only if it started Multi itself. If Multi was started on the device, the app only reads along.
- Auto/fixed integration: `05` reply byte 4 (and status `p[4]`) = 1 auto, 0 fixed. Set it with `02 01` / `02 00`. With fixed, `01 <int32 µs>` sets the time, and the next measurement really uses it (100 ms tested). The device menu toggles the same flag.
- `26` replies 180 bytes without echo (`1f 00 ff ff …`, float tables). Not decoded, read-only.
- `0B` replies **without** the addr/cmd echo (`98 FF …`, 63 bytes).
- `13` returns **5596 bytes**: the 2912-byte layout below, then 671 floats of a second spectrum (different spectral weighting, probably uncalibrated).
- Offset 184 (integration time) is in **ms**, not µs.
- The spectrum is in mW/m²/nm: lux computed from it matches the device lux exactly.


## Transport
- STM32 USB CDC virtual COM port, VID `0x0483`, PID `0x5741` (`stmcdc.inf`). On macOS: `/dev/cu.usbmodem*`, no driver needed.
- 8N1. The Windows tool opens the port, sends one command, reads the reply, and closes the port for every command (`0x4E9790`). Timeouts are 100 ms.
- Two framings. `0x40DB00` tries **framed** first (`0x410180`), then **legacy** with address `0x8C`, then legacy with `0x25` (= `COMMID=37` in `hpcs.cfg`).

### Legacy (115200 baud), `0x40DBA0`…`0x410070`
```
TX: addr cmd [payload]          (a sum checksum is computed but never sent)
RX: addr cmd [payload]          (fixed length per command, see table)
```

### Framed (921600 baud), `0x411A50`
```
FC lenHi lenLo cmd payload[len] xor(lenHi..last payload byte)
```
The reply uses the same frame. The tool skips bytes until it sees `FC`, then checks the echoed `cmd` and the XOR.

## Commands (cmd byte is identical in both framings)
| cmd | function (OHSP.exe) | TX payload | legacy RX total | reply payload |
|---|---|---|---|---|
| 00 / FA | identify (`40DBA0` / `410180`) | – | 16 | model[10] ASCII + 4 bytes (legacy) / + u32 (framed) |
| 01 | set integration (`40E280`) | int32 LE µs (= round(ms·1000)); the tool sleeps 50 ms before | 2 | framed: [1]=ok |
| 02 | integration flag (`40E3C0`) | 1 byte bool | 2 | – |
| 03 | status (`40E510`) | – | 9 | p[1]=1 → result ready; p[3]=0 → idle/aborted |
| 05 | get integration (`40E680`) | – | 7 | u32 LE µs, 1 byte flag |
| 0B | device info (`40E7B0`) | – | 63 | 60 bytes |
| 0D | **write** calibration block, 60-byte chunks (`40DF60`) | – | 2 | *not implemented (dangerous)* |
| 0E | start measurement (`40E160`) | 1 byte mode: 1 = auto-integration, 2 = fixed | 2 | – |
| 13 | read result (`40E610` → `410070`) | – | 4-byte header `addr 13 lenHi lenLo` + len | record (see below) |
| 19, 1A xx, 1B, 1C | calibration-dialog commands | | | not used |
| 25 | stop / leave remote mode (`40F260`) | – | 2 | – |
| 26 | read parameter block (`40E8E0`) | – | 196 for model ≥ 500 | |
| 27 | **write** parameter block (`40E9F0`) | | | *not implemented* |
| 2A | clock/status (`40FBC0`) | – | 19 | |
| 2B | write clock/status (`40FEB0`) | | | not used |

## Measurement flow ("Testing" thread `0x445180`)
1. `05`: read the integration time.
2. `0E mode`: start the measurement.
3. Wait about the integration time, then poll `03` until p[1]==1. The tool polls up to 25×, then 10× with 100 ms sleep.
4. `13`: read the record (up to 10 retries), then parse it (`0x401490` → model parser).
5. Auto mode: if the integration time changed a lot, send `0E 01` again (auto-ranging loop).
6. When done: `25`.

The "Listening" thread (`0x444CA0`) identifies the device every 500 ms. After a successful identify it reads `13`, `05` and `2A`.

## Model mapping (`0x43C500`)
The model string is compared with a table of ~120 names. `HPCS-320` → model code **504 (0x1F8)**. Its parser is `0x40D460`, and it sets the pixel count to 671. Model codes ≥ 500 change several block lengths.

## Record layout, HPCS-320 (requires uint16 at offset 10 ≥ 1020)
| off | type | field (OHSP DB name) |
|---|---|---|
| 0 | char[10] | model |
| 10 | u16 | firmware version |
| 12 | 24 bytes | unknown |
| 36 | 11×f32 | Lx, Efc (fc), CCT, Duv, x, y, u, v, u′, v′, SDCM |
| 80 | f32 | Ra |
| 84 | 15×f32 | R1…R15 |
| 144 | 10×f32 | S/P, dominant λ, purity, half width, peak λ, centre λ, centroid λ, R-ratio, G-ratio, B-ratio |
| 184 | f32 | integration time in µs (the tool divides by 1000) |
| 188 | f32 | peak signal |
| 192 | f32 | dark signal |
| 196 | f32 | dark DAC |
| 200 | char[11] | date `YYYY-MM-DD` (replaced by PC time if year < 2010) |
| 211 | char[9] | time `hh:mm:ss` |
| 220 | 671×f32 | spectrum, 1 nm steps, index = λ − wave_start (UI label: mW/m²/nm) |
| 2904 | f32 | wave_start (nm) |
| 2908 | f32 | wave_end (nm) |

Total: 2912 bytes. The field → name mapping comes from the SQLite insert in `0x43F980`.
