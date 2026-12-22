# GBAC — Grounded Bounded Agent Control for a Marlin FDM Printer

## What this is

A closed-loop inspection and bounded-correction pipeline for FDM 3D printing. The goal is **not** blind autonomy—it is a system that can safely say **no**, prove why it acted or refused, and log every decision in `runs/<id>/audit.jsonl`.

- **Printer:** NEX Enclosed FDM printer, stationary-XY bed (drops along Z), **Marlin 2.0.9.7** over USB-B serial (`COM8`, CH340, `250000` baud), verified `310x340x400 mm` envelope (`M211 S1` ON), heated bed, PLA. Physical nozzle diameter and bed material are unverified over serial.
- **Camera:** One fixed top-down view (currently a phone on WiFi exposing an MJPEG snapshot URL, `1920x1080`).

## Agent architecture & pipeline

Host streams `.gcode` over USB serial (`StreamRunner` + `SerialPrinterClient`). On inspected layers:

    Stream -> Park & Capture -> Return & Resume -> Vision -> Gate -> Guard -> Info -> Planner -> Validator -> Executor -> Verifier -> Supervisor

1. **Stream & Park (`gbac/stream_runner.py`, `gbac/serial_transport.py`):** Stream 1 line per `ok\n`, track modal `G90`/`G91` & `M82`/`M83`, capture _after_ layer `N` finishes via relative Z-hop (`<= 0.5 mm` @ `F300`) + XY park + `M400` + settle, then return and resume before slow model calls run (Pipelined Snap-and-Go).
2. **Capture (`gbac/capture.py`):** Grab frame via `FrameSource` and read live state (`M114`, `M105`, `M221`). Never move the toolhead or let a model guess the layer number.
3. **Vision (`gbac/vision.py`):** VLM inspects **pixels only** (zero job metadata) at `temperature=0` and returns `VisionReport` JSON (`gbac/schemas/vision_report.schema.json`).
4. **Vision Gate (`gbac/gate.py`):** Pure code. Checks parse status -> `assessable` -> `pending_rollback` -> `confidence` (retakes once on `unassessable`/`low`, then escalates) -> class (`clean` stores reference frame; `warping_detachment`/`spaghetti` escalate immediately; fixable classes route to guard).
5. **Measurement Guard (`gbac/guard.py`):** Pure code. Refuses unless pixel roughness exceeds threshold and drifts in the defect direction vs. the clean reference frame (`delta_rough > 0`; plus `delta_gap > 0` for `under_extrusion`). Fails closed if threshold is unset.
6. **Info Agent (`gbac/info.py`, `gbac/history.py`):** Read-only `PlannerContext` from live `PrinterState`, `Job`, `Envelope.allowed_actions()`, and SQLite `must_not_repeat` history.
7. **Planner (`gbac/planner.py`):** LLM proposes bounded G-code from the request `allowlist`, or `wait` / `escalate_human` (`gbac/schemas/fix_plan.schema.json`). Client-side allowlist check runs before the validator.
8. **Validator (`gbac/validator.py`, `gbac/envelope.py`):** Pure code, no I/O. Sole authority on command legality against `configs/envelope.json`. All-or-nothing; refuses with rule + reason, never clamps or rewrites.
9. **Executor (`gbac/executor.py`):** Sends only validator-approved commands from the same cycle, then reads back live printer state. Withholds all writes to `runs/<id>/proposed.jsonl` in `dryrun`.
10. **Verifier & Supervisor (`gbac/verifier.py`, `gbac/supervisor.py`, `gbac/pipeline.py`):** At `fix_layer`, compares `delta_roughness` against pre-fix frame. Non-`better` outcomes roll back **all** commands in the fix and flag a human. Any `HumanFlag` or `safety_flag` halts streaming and calls `cancel()` (`M104 S0`, `M140 S0`, `M107`).

## Hard invariants — never violate, never "improve"

1. **Validator authority:** `gbac/validator.py` is the only authority on whether a command may be sent. Nothing bypasses it.
2. **Safety envelope (all or nothing, data in `configs/envelope.json`):** Allowlist only (`M221` flow `90–110%` cumulative, `M220` speed `80–110%`, `M104` within `±15°C` of `job.hotend_target_c` and `<= 260°C`, max `2` commands/cycle, max `1` replan). No Z-offset / `SET_GCODE_OFFSET` / `M290` (`Cap:BABYSTEPPING:0`).
3. **Frozen schemas:** `gbac/schemas/*.json` are frozen. If a field is wrong, stop and ask—never edit schemas to make code pass.
4. **No live printer sends during development/tests:** Never open `COM8` or send G-code to real hardware in automated runs. Use mock/fake serial transports; `dryrun` must write nothing.
5. **Camera timeout watchdog:** A camera timeout must never leave the printer parked/paused. The watchdog returns and resumes (or safely cools and cancels on fatal transport failure).
6. **Vision sees pixels only:** Never attach job metadata or printer telemetry to VLM prompts (prevents measured confirmation bias).
7. **Readback is truth:** `ok\n` is not proof a fix landed; live readback (`M221`, `M105`, `M114`) is required. Never auto-resume after a `safety_flag`, `HumanFlag`, or while `pending_rollback` is active.

## Verified Marlin 2.0.9.7 facts this design depends on — do not contradict them

- **Serial & boot:** `COM8 @ 250000`, ACK is `ok\n` (`6F 6B 0A`, `ADVANCED_OK` OFF). Opening CH340 triggers DTR reboot (~1.5–2.5 s banner); drain before sending.
- **No EEPROM (`Cap:EEPROM:0`):** Nothing persists across reboots. Session start must send `M110 N0`, `M85 S0`, `M301 P32.37 I3.21 D81.54` (hardcoded default is `P22.20 I1.08 D114.00`), `M221 S100`, `G90`, then verify `M221` and `M114`.
- **No emergency parser (`Cap:EMERGENCY_PARSER:0`):** `M112`/`M410`/`M108` wait behind queued moves. Stream strictly 1 line per `ok\n`.
- **Slow Z & capped E (`M201`/`M203`):** `M203 X300 Y300 Z5 E25` (mm/s), `M201 X500 Y500 Z3 E1000` (mm/s²). Z is capped at `F300` & `3 mm/s²`; E is capped at `F1500`; `M201` XY `500` caps `M204`'s `1000`.
- **Flow & telemetry:** `M200 S0` (volumetric OFF -> `M221` scales linear `E` mm). `M503` omits `M221`; bare `M221` echoes `echo:E0 Flow: 100%`. `M114` appends `Count A:0B:0 Z:640000` (no space between `A:` and `B:`)—parse X/Y/Z/E strictly before `Count`.
- **Keepalives & blocking commands:** Emits `echo:busy: processing` every ~2 s during blocking commands (`G28` emits ~42 lines / ~84 s) and `0` bytes while idle (verified `92.03 s` after `M85 S0`). Reset read timeouts on `busy:`.
- **Disabled / unknown in firmware:** `M304` (bang-bang bed), `M420` (`Cap:AUTOLEVEL:0`), `M851` (`Cap:Z_PROBE:0`), `M290` (`Cap:BABYSTEPPING:0`), `M500`, `M73`, `SET_GCODE_OFFSET`, and all Klipper macros (`PAUSE`/`RESUME`/`SAVE_GCODE_STATE`).
- **Still unverified on hardware (do not assume):** `M220` live readback behavior, `M84 S0` stepper hold beyond `92 s` (send `M84 S0` defensively, verify in lab), exact camera-clear park XY.

## How to verify

- Run `python -m pytest -q`. It must pass before you claim any change is done.
- If editing `dashboard/`, run `npm run build` inside `dashboard/`.
- Marlin exposes no Klipper `print_time`: measure physical Snap-and-Go pause duration with `time.monotonic()` from pre-park `M400` completion to return-move `M400` completion (not total VLM wall clock).

## Deeper references (read only when relevant)

- `docs/printer_profile.md` & `printer_profile.json` — verbatim `COM8` serial telemetry & unknowns table
- `configs/envelope.json` — single source of truth for safety bounds
- `BUILD_BRIEF.md` & `gbac/schemas/*.json` — node contracts & frozen JSON schemas

## Do not

- Invent printer behaviour or mark unprobed Marlin commands as verified. If a contract or hardware check is missing, leave a marked stub.
- Add a dependency without stating it explicitly in your reply.
