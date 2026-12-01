# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A native macOS replacement (Python + PySide6) for the Windows-only OHSP 1.50 software of the **HPCS-320** handheld spectrometer. The serial protocol was reverse-engineered from `OHSP.exe` (inside `../OHSP_Setup1.50-320-210929.exe`). The protocol was **verified on the real device (HPCS-320B) on 2026-11-17**. See "Verified on hardware" in `PROTOCOL.md`: legacy framing, address `0x32`. The simulator mimics it. `PROTOCOL.md` is the authoritative protocol/record-layout reference and cites the `OHSP.exe` function addresses for each finding.

The UI text, the README and all messages are in **German**. Keep it that way.

## Commands

The venv deliberately lives **outside** the Synology-synced project folder: `~/.venvs/hpcs320` (Python 3.11 from `/usr/local/bin/python3`, dependencies in `requirements.txt`). Do not create a `.venv` inside the project.

```bash
~/.venvs/hpcs320/bin/python -m pytest -q tests                          # all tests
~/.venvs/hpcs320/bin/python -m pytest -q tests/test_device.py::test_record_roundtrip   # single test
~/.venvs/hpcs320/bin/python -W ignore -m hpcs gui                       # GUI (also: double-click "HPCS-320 Studio.command")
~/.venvs/hpcs320/bin/python -W ignore -m hpcs probe --port simulator -v # CLI end-to-end run, writes ./diagnose/
~/.venvs/hpcs320/bin/python -m hpcs probe -v                            # first run with the real device: saves hex log + raw records
```

Headless GUI check: run with `QT_QPA_PLATFORM=offscreen`, select the port `"simulator"`, drive `MainWindow` with `QTimer`s and save screenshots with `widget.grab()`. Before creating the window:

- point `hpcs.storage.DATA_DIR` at a temp dir, so the user's history DB is not touched
- replace `hpcs.app.QtCore.QSettings` with an INI-file factory in that temp dir, so the user's preferences are not touched

There is no linter/formatter config. Git repo is public on GitHub (markuh29/hopoocolor-software-for-mac): never commit personal paths, `diagnose/` dumps or the vendor installer.

## Architecture

Layered, each layer used only by the one above:

- `protocol.py` – `Link` speaks two framings over any `Transport` (`write/read/reset_input_buffer/set_baudrate/close`):
  - **legacy** (115200, `[addr, cmd, payload]`, fixed reply lengths, addr `0x8C` then `0x25`)
  - **framed** (921600, `FC lenHi lenLo cmd payload xor`)

  `identify()` tries framed first, then legacy, mirroring OHSP.exe. `Link.command()` returns only the reply *payload*, so callers are framing-agnostic. The one exception is command `0x13`, which has its own length-prefixed path (`read_record`).
- `device.py` – `Device` holds the command set and the measurement flow `measure()` (`05` → `0E mode` → poll `03` until `p[1]==1` → `13`). `SerialTransport` wraps pyserial. `Device.open("simulator")` swaps in the simulator.
- `simulator.py` – `SimulatedDevice` implements the `Transport` interface and answers both framings byte-exactly. It builds its records with `record.build_record`. If you change protocol or record handling, update the simulator in step, or the tests will no longer reflect the real-device assumptions.
- `record.py` – parse/build the 2912-byte HPCS-320 measurement record: 671 float spectrum points at 1 nm from `wave_start`, plus device-computed values.
- `average.py` – `average_records()` merges N single records: mean spectrum on the common grid, mean device values and Ri, plus stats (σ/min/max/values). The GUI stores these stats in `Measurement.extra["avg"]`.
- `stability.py` – `StabilityTracker` for the auto-stable mode (pure Python, `tests/test_stability.py`):
  - Readings are grouped into blocks of `block`, and each block gives one mean.
  - The light is `STABLE` only when the last `means` block means agree, i.e. max − min ≤ `Tolerance` (lux in % of the mean, CCT in K, Duv absolute). A fixed reading count alone is never enough, which is what the user asked for: "really compare the averages".
  - Older means that no longer agree are dropped, counted in `dropped`.
  - With `wait_change_from` set, comparing starts only after 2 consecutive block means differ from the last saved values.
  - `items` = the readings of the compared blocks (what gets saved). `all_items()` adds the unfinished block, for ★.
- `colorimetry.py` – the program's own calculations from the spectrum (colour-science):
  - XYZ/lux, CCT/Duv (Ohno 2013), CRI, PPFD, bands; plus helpers for the diagrams (ANSI quadrangles / SDCM ellipses from `data/*.txt`).
  - **TM-30, Academy SSI (reference at own McCamy CCT) and TLCI deliberately replicate the LED Evaluator** (`../../../Eigene Blogs/led_evaluator/led_eval/color_metrics.py`). `tlci.py`/`tlci_data.py` are verbatim copies of its files. Keep the numbers identical: the quality metrics use the spectrum aligned to 380–780 nm, the photometry uses a zero-padded 360–830 nm spectrum.
  - `duv_to_cc()` / `gm_correction()` mirror the evaluator's Duv→CC approximation (`DUV_PER_CC_FILTER_NUMBER = 0.004 / 3.5` in `led_eval/scoring.py`). `cc_quality`/`duv_quality`/`mired_quality` copy its `quality_label` thresholds. Keep them in sync.
  - The spectrum unit is mW/m²/nm (verified on 300 real HPCS exports). `guess_spectral_scale()` still cross-checks it against the device lux.
- `storage.py` – `Measurement` holds:
  - device values, `spectrum_w` in W/m²/nm and the computed `Metrics`
  - `extra["meta"]`: light, series, plan fields `cct_set`/`brightness_pct`/`channel`/`hue`/`reflector`, flags `manual` (★), `auto`, `copy_of`
  - `extra["avg"]`: averaging stats

  `History` persists JSON blobs in SQLite under `~/Library/Application Support/HPCS320/` behind an in-memory cache. `Metrics.from_dict` ignores unknown keys, so older and newer stored records keep loading.
- `filters.py` – pure filter maths (`tests/test_filters.py`):
  - `ct_correction`/`match_plan`: CTO/CTB gels (up to 2) + G/M via `gm_correction`, towards a target CCT or a target light (ΔDuv). Shared by the cockpit, `ExposureView` and the PDF report.
  - `filter_analysis`: filter test = transmission filt/ref per nm (NaN below 1 % of the reference peak), per band, 50 % edges, mired/CC shift, verdict. The HPCS-320B measures **380–780 nm only**, so real UV below 380 nm is not measurable; the UI says so.
- `settools.py` – film-set maths (`tests/test_settools.py`): incident f/T-stop (N² = E·t·S/C), ND to a wanted stop, inverse-square distance, linear dimmer, `compare()` of a light against the reference light, `adjust_plan()` (how to bring one light to a target lux, depending on its kind: point / area / ambient – ambient never gets a distance, but ND gel/nets), and `LightBoard` (named lights + reference ★ + per-light `props` kind/dist/dim, which survive re-measuring, persisted to `DATA_DIR/set_board.json`).
- `setview.py` – `SetView`, the **Set mode** page (toolbar switch *Labor / Set*, Ctrl+1/Ctrl+2, stored as `app_mode`): big live read-outs, light board table (first row = live measurement, column Abstand · Dimmer), "Licht anpassen" under the board (choose a board light, edit its kind/distance/dimmer, target = wanted T-stop / like ★ / ratio to ★ / own lux, optionally use the live value), plus camera/ND and contrast on the right. `MainWindow.stack` swaps it with the lab layout; in set mode `update_views()` only feeds `SetView`. Red-light night mode = `NIGHT_CSS` appended to the window stylesheet by `MainWindow._apply_style()`.
- `evaluator_export.py` – the interface to the LED Evaluator. It writes the vertical HPCS CSV that the evaluator's `led_eval/csv_import.py` parses, with filenames `<plan tokens>_OHS-HHMMSS.csv` read by its `upload_matching.py` (capture time = last 6-digit group; tokens `3200K`, `50pct`, `hue240`, `Red`, `BDR-W55`). `import_hpcs_csv()` reads such files back in. `tests/test_evaluator.py` runs the evaluator's own parser against the export (read-only, `sys.dont_write_bytecode`), so keep it passing when changing either side.
- `export.py` – CSV table (`;`-separated) and JSON. `to_pdf()` delegates to `report.py`.
- `report.py` – the detailed PDF report (reportlab canvas, landscape A4).
  - Layout, colours, header/footer/watermark and chart types are copied from the LED Evaluator's `led_eval/pdf_report.py`, so both reports look alike.
  - Per measurement (9 pages, 8 without an averaging page): overview, chromaticity (CIE 1931 + ANSI/MacAdam detail + filters), CRI, three TM-30 pages, camera (TLCI/SSI/exposure), averaging statistics (only when n > 1), 1 nm spectral table.
  - For several measurements, series pages come first (table, spectra, chromaticities, trends).
  - Helvetica is WinAnsi: umlauts, °, µ, ², ± and × work. Arrows, primes, Greek letters, ≈ and ★ do not, and `_clean()` replaces them.
- `views.py` – all pyqtgraph/QPainter visualisations. `CockpitView` (first tab) combines big read-outs, spectrum, chroma detail, CRI, TM-30 and the gel plan for a target ("Aktuelles Licht als Ziel"); "Großansicht" hides the side panels. `FilterTestView` holds a deep-copied reference (no filter) and compares the current measurement against it. Every view has a `display(m[, overlays])` method, never `show()`, to avoid shadowing `QWidget.show`.
- `app.py` – the main window, the capture dock and the control bar:
  - `CapturePanel` (dock): light, series, plan, averaging, constant and auto-stable settings, export folder.
  - `ControlBar`, the large bar above the views: mode segment *Einzeln / Konstant / Auto-Stabil* plus the big Start/Stopp, ★ Speichern and Fortfahren buttons and a status line. `MainWindow._update_controls()` derives all button states from `const_running`, `stable_state` (`None`/`measuring`/`finalizing`/`paused`), `measuring` and `connected`.
  - All device I/O runs in `DeviceWorker` on a `QThread`. `do_cycle` = N measurements → average → `Measurement.from_record`, with the metrics computed in the worker thread. It is reached only through Qt signals.
  - **Thread rule (after a real SIGBUS crash):** worker→GUI signals carry only `str`/`int`/`float`/`bool`. Python objects (identity, Measurement, stats) go through `DeviceWorker.results` (`queue.Queue`) plus a bare `ready` signal, drained by `MainWindow._drain_results`.
    - Never connect worker signals to lambdas: PySide runs those in the worker thread.
    - The hex log is only produced while the log dock is visible (`worker.log_enabled`).
    - `main()` enables `faulthandler` into `~/Library/Application Support/HPCS320/crash.log`.
  - Auto-stable mode: the worker slot `do_reading` returns one record plus a live `Measurement` and feeds the GUI's `StabilityTracker`. Once the tracker reports stable, or ★ is pressed, the GUI puts the window's records into `worker.inbox` and emits `req_finalize`. `do_finalize` averages them and returns a `"cycle"` result tagged `"stable"`, which is stored with `meta["stable"]` and `manual=True`. The run then pauses until `continue_run()`.
  - Constant mode is a timer-driven loop of cycles in `MainWindow`. `save_now()` stores a marked deep copy of the last cycle result without stopping the loop.
  - Only the visible tab is redrawn (`update_views`).
- `cli.py` / `__main__.py` – `ports`, `probe`, `gui` (default).

Device-reported values and the program's own spectrum-derived values are deliberately shown side by side as a cross-check. Do not replace one with the other.

## Constraints

- **Never implement the device write commands `0x0D` (calibration) or `0x27` (parameters).** They could destroy the instrument's calibration.
- **Do not modify the LED Evaluator** (`…/Eigene Blogs/led_evaluator`). It is the user's separate final-evaluation app. Read it for format/metric reference only, and never write `__pycache__` or other files into it.
- Assumptions still to confirm on hardware are listed in `README.md` ("Erster Test mit dem Gerät"):
  - Framing, the `0E` modes and the spectrum unit are confirmed on the HPCS-320B (see `PROTOCOL.md`): `0E 01` = single measurement, `0E 02` = continuous Multi mode. Auto/fixed integration is a separate setting: `02 01`/`02 00`, plus `01 <µs>` for the time. The app's "Automatisch/Fest" maps to that (`DeviceWorker._apply_integration`), not to the start mode.
- Diagnostic files from a real device session (`diagnose/*.log`, `record-*.bin`) are the ground truth for fixing the protocol.
- To reverse-engineer further: unpack the installer with `7z x` into a scratch dir and analyse `OHSP.exe` (32-bit PE) with radare2 or capstone. Note that r2's stack-pointer tracking is wrong across stdcall/thiscall calls, so compute callee cleanup from each target's `ret N`.
