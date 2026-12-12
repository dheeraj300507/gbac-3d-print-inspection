# GBAC - closed-loop defect detection for an FDM printer

## What this is
A pipeline that inspects an FDM print layer by layer and applies bounded corrections.
Printer: Elegoo Neptune 4 class, Klipper + Moonraker, 225x225x265mm, 0.4mm nozzle, PLA.
Camera: one fixed top-down view, currently a phone on WiFi exposing an mjpg snapshot URL. 1920x1080.

## Hard invariants - never violate, never "improve"
1. The validator is the only authority on whether a command may be sent. Nothing bypasses it.
2. Safety envelope, all or nothing: flow M221 90-110 cumulative, speed M220 80-110, hotend within 15C of target and never above 260C, Z offset 0.05mm per step and 0.2mm total, at most 2 commands per cycle, allowlist only.
3. /schemas/*.json are frozen. If a field is wrong, stop and ask. Do not edit them to make code pass.
4. Never send a real G-code command to a real printer. Everything runs against the mock or the simulator.
5. A camera timeout must never leave the printer paused. The watchdog resumes.

## Klipper facts this design depends on - do not contradict them
- Stock PAUSE does not park the toolhead and does not flush queued moves.
- RESUME restores position only. M220/M221 restore is SAVE/RESTORE_GCODE_STATE.
- Klipper has ONE toolhead move queue, so return travel, un-hop and prime all run before the next extruding move. The resume leg is idle time for the part.
- Lines after a bare PAUSE in the print file are held until RESUME.
- PAUSE and RESUME only exist if [pause_resume] is in printer.cfg.
- M600 does not exist in Klipper. Unknown commands fail silently.
- idle_timeout defaults to 600s and turns heaters and steppers off.

## How to verify
Run `pytest -q`. It must pass before you claim a change is done.
Measure pause durations in Klipper print_time, never wall clock.


## Do not
- Invent printer behaviour. If the contracts are silent, leave a marked stub.
- Add a dependency without saying so in your reply.