# GBAC: closed-loop defect detection and correction

Starter repo for the Elegoo Neptune 4 class printer running Klipper and Moonraker.

What works today: the whole loop runs end to end, with the vision and planner nodes
returning canned JSON. No GPU, no camera, no printer, no Docker.

## Run it

    python -m gbac --mode mock --max-layer 30

That writes an audit log to `runs/<run_id>/audit.jsonl` and prints a summary. In mock
mode with no frames in `fixtures/frames/`, the capture node uses deterministic
placeholder bytes and says so in the audit log (`"source": "placeholder"`). Nothing is
measured from them.

`--mode dryrun` needs a real Moonraker on `MOONRAKER_URL`: it reads the printer and
withholds every write, writing the approved commands to `runs/<id>/proposed.jsonl`.
`--mode live` sends. Point it at the simulator on `localhost:7125` first.

## Test it

    python -m pytest -q

The suite must be green before you change anything. It is the only thing that tells
you a change did not break the safety envelope.

## What is where

| Path | What it is |
|---|---|
| `BUILD_BRIEF.md` | What each node does, what it must never do, and the invariants. Read this before editing anything. |
| `configs/envelope.json` | The safety envelope as data. PROPOSED, not approved. |
| `configs/job.example.json` | Job metadata the vision prompt and the planner need. |
| `gbac/schemas/` | The three JSON contracts: vision report, fix plan, validation verdict. |
| `gbac/validator.py` | Node 6. Pure functions, no I/O, refuses and never clamps. |
| `gbac/moonraker.py` | Client over the ten-call endpoint subset. |
| `gbac/pipeline.py` | The state machine that runs the loop. |
| `gbac/nodes/` | One module per node. |

## Dependencies

Runtime: `requests` (Moonraker over HTTP), `jsonschema` (validate model replies against
the same schema file the model is constrained by). Dev: `pytest`. Nothing else.

`opencv` and `pillow` are deliberately absent: nothing decodes pixels yet. Add them when
the verifier gets a real comparer.

## What is NOT built yet

- The vision and planner nodes are stubs returning canned JSON (`fixtures/`).
- The verifier's tolerance is unset in the design, so `DifferenceVerifier` answers
  `inconclusive` with reason `tolerance_unset` instead of guessing a number.
- No WebSocket feed. The loop is driven by the layer number it is given, not by a
  `printer.objects.subscribe` event. That is the first thing to add when it meets a
  real print.
- No dashboard, no SQLite `fix_attempts` table. `recent_attempts` is passed as an
  empty list.
- The mock transport in `gbac/mock_transport.py` is a test stub. No timing, accuracy
  or API number may come from it.
- `gbac/llm.py` and the `HttpVision` / `HttpPlanner` classes have not been run against
  the serving endpoint. The request shape is the documented one; proving it is the
  first job when the GPU box is available.
