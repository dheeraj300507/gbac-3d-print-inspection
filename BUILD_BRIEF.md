# Build brief

Written for a coding agent working in this repo, and for the three people reviewing
its work. Short sentences, hard rules. If a change conflicts with anything here, the
brief wins and the change is wrong.

## What this system is

A closed-loop monitor for an FDM printer. The printer pauses at chosen layers, a fixed
top-down camera photographs the top layer, a vision model reports any defect, a planner
proposes a small bounded correction, plain code checks that correction against a numeric
envelope, and the correction is applied. Mechanical defects go to a human instead.

The cost being minimised is the pause. Everything inside the pause is paid on every
inspection, so nothing slow goes inside it.

## The nine nodes

Node 3 (the dual-model gate) is dropped in the current build: one vision model, no
second check. Eight run.

| # | Node | Kind | Does | Must never |
|---|---|---|---|---|
| 1 | Capture | code | On the pause, photograph the top layer and read printer state from Moonraker | Move the toolhead. Command anything. Guess the layer number |
| 2 | Vision | VLM | Return one JSON object matching `gbac/schemas/vision_report.schema.json` | Output a layer number. Claim a correction worked. Output anything but the JSON object |
| 3 | ~~Dual-model gate~~ | dropped | | |
| 4 | Info agent | code | Assemble `PlannerContext` from live state, job metadata and the envelope | Write anything. Send G-code |
| 5 | Planner | LLM | Propose at most two bounded commands, or escalate | Touch the printer. Invent a command outside `allowed_actions`. Exceed two commands |
| 6 | Validator | code | Refuse any command outside the envelope, with a specific reason | Clamp, rewrite, reorder or drop a command. Call a model. Do I/O |
| 7 | Executor | code | Send only commands the validator allowed in this same cycle | Send a command the validator refused. Send half a plan. Send anything in `dryrun` |
| 8 | Verifier | code | Compare the defect region at the fix layer against the frame it was seen on | Claim `better` without a tolerance. Invent a tolerance |
| 9 | Supervisor | LLM + code | Route between nodes, decide resume or human, write the audit log | Resume after a safety flag. Resume with a rollback pending. Override a code rule |

## The safety envelope

Numbers live in `configs/envelope.json`. They are PROPOSED and not approved. The system
is dry run only until the lab technician signs them off.

| Lever | Command | Range | Extra rule |
|---|---|---|---|
| Flow | `M221 S<n>` | 90 to 110 | absolute percent, so this is the cumulative value from print start |
| Speed | `M220 S<n>` | 80 to 110 | absolute percent |
| Hotend | `M104 S<n>` | within 15 C of the job target | never above 260 C |
| Z offset | `SET_GCODE_OFFSET Z=<v>` or `Z_ADJUST=<d>` | 0.05 mm per step | 0.2 mm total from print start |
| Everything else | | blocked | allowlist, not a blocklist |

At most 2 commands per cycle. One active fix per defect class. All or nothing: if any
command in a plan is refused, none are sent.

## Invariants

These are the rules a change must not break. Each one has a test.

1. **The validator refuses, it never clamps.** A refused command comes back with a rule
   name and a reason a person can read. It is never silently adjusted into range.
2. **All or nothing.** `ValidationVerdict.allowed` is true only when every command in the
   plan is allowed. The executor sends `verdict.commands` filtered to `allowed`, and that
   filter is only safe because a partially allowed plan is never `allowed`.
3. **Allowlist only.** A command family not in `envelope.allowlist` is refused, whatever
   it does. There is no blocklist to fall through.
4. **`assessable` is checked before `primary_class`.** A vision reply with
   `assessable: false` is never read as clean. Neither is a reply that failed to parse.
5. **Low confidence never authorises a fix.** It retakes once, then flags a human and
   stays paused.
6. **No auto-resume after a safety flag, and none with a rollback pending.**
7. **The readback is the truth.** After any fix, `gcode_move.extrude_factor` (and the
   other factors) are read back from Moonraker. `ok` from `gcode.script` and the
   planner's own words are not evidence.
8. **No model output is executed directly.** Every command string goes through
   `gbac/validator.py` first, and the executor only ever sees the verdict.
9. **`dryrun` writes nothing.** Reads are real, writes are withheld and written to
   `runs/<id>/proposed.jsonl` for a person to apply.
10. **Every decision is in the audit log.** One JSONL record per event, append only, no
    rewriting history.

## Field decisions (already reconciled, do not re-open)

- Six vision classes, no `first_layer_issue`. `stringing` in older prose means
  `stringing_oozing`.
- `confidence` is the enum `high | medium | low`. There is no numeric threshold.
- The plan field is `commands`, never `action`.
- `layer` comes from capture metadata, never from the model.
- `model` and `decoding` on a `FixPlan` are added by code, so they are not in
  `fix_plan.schema.json`.

## How to run it

    python -m pytest -q                          # must be green
    python -m gbac --mode mock --max-layer 30    # the loop, end to end, no hardware
    python -m gbac --mode dryrun --max-layer 30  # real reads, writes withheld

`--mode live` talks to whatever `MOONRAKER_URL` points at. Point it at the simulator on
`localhost:7125` (simulator spec section 1.1), not at the printer.

## How to add a node or change one

1. Change the contract in `gbac/schemas/` first, or the dataclass in the node's module.
2. Write the failing test in `tests/`.
3. Make the smallest change that passes it.
4. Run the whole suite. If a test you did not touch went red, you broke an invariant.

## Where the truth lives

- Contracts, field by field: `gbac/schemas/` and the dataclasses.
- The envelope: `configs/envelope.json`, and nowhere else. Never hardcode a limit.
- The printer's behaviour: Moonraker, always. Not a comment, not a mock.
