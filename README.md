# GBAC — Agentic 3D Print Inspection

An agent pipeline that watches a 3D print layer by layer, decides whether something has gone wrong, and either issues a correction or stops and asks a human.

The design goal is not autonomy. It is **a system that can say no, and can show you why.**

---

## The problem

A 3D print fails slowly. Under-extrusion, over-extrusion and stringing all develop over many layers, and by the time they are obvious the part is scrap. A vision model can be pointed at a camera frame and asked what it sees, but a model's opinion is not evidence, and a printer that acts on an opinion is worse than one that does nothing.

GBAC puts four checks between a model's opinion and a machine command.

## The pipeline

    Vision -> Gate -> MeasurementGuard -> Planner -> Validator -> Executor -> Verifier

- **Vision** reads the camera frame and returns a claim: defect class, severity, confidence, region.
- **Gate** evaluates the vision result (parseable, assessable, confidence, fixable) and routes to resume, retake, plan, or escalate.
- **MeasurementGuard** measures the frame and refuses unless the measurement corroborates the claim.
- **Planner** proposes a fix, drawn from an allowlist of printer commands.
- **Validator** checks the proposal against a safety envelope before anything is sent.
- **Executor** dispatches the command.
- **Verifier** compares the next frame against the previous one and rolls back if the correction made things worse.

Every stage writes to `audit.jsonl`. Every model call records the model name, the rendered prompt, its hash, and a call id.

## The four guarantees

### 1. A claim has to match the evidence

`MeasurementGuard.evaluate` checks more than whether a zone exceeds the configured roughness threshold. Relative to a clean reference frame captured earlier in the same job, it requires `delta_rough > 0` for every defect class, and additionally requires `delta_gap > 0` (a widening interior dark-gap fraction) only when `defect_class` is `under_extrusion`. `over_extrusion` and `stringing_oozing` have no defect-specific direction check beyond `delta_rough > 0`.

If the threshold or direction check fails, the guard writes `guard_blocked`, routes to human escalation, and makes zero planner or executor calls.

### 2. The planner cannot ask for anything it was not given

The planner's reply is checked against an allowlist before it reaches the validator. A multi-command reply, or a command outside the allowlist, is rejected client-side immediately, with no retry.

### 3. Vision sees pixels, not context

Vision receives the image and nothing else. Job metadata (material, layer height, temperatures) goes to the planner only.

This is not tidiness. It was measured: the same PNG at temperature 0.0 was reported as a defect 4 times out of 4 when job metadata was attached to the request, and clean 2 times out of 2 when the context was empty. The model was being primed by the context rather than reading the pixels.

### 4. Failure means stop, not guess

A malformed reply gets one repair attempt. If that also fails, the run escalates. A 429 from the model provider is never retried. An ambiguous measurement escalates.

The system has more escalation paths than it has automation paths, deliberately.

## What it does not do

- **No defect-specific direction check for `over_extrusion` or `stringing_oozing`.** Those classes only require `delta_rough > 0` relative to the reference frame, so a mislabelled fixable defect on a genuinely rough frame passes the guard. That path is caught downstream by the safety envelope and the verifier's rollback instead.
- **No single model was both precise and sensitive** on this raster during evaluation. Some flagged clean frames, one missed the real defect, one truncated its reply, two timed out. That is the argument for measurement-deciding rather than model-deciding.
- **The physical loop is a bonus, not a claim.** The demonstration runs against a real camera frame and a real model, with printer commands dispatched to a mock transport.

## Running it

Requires Python 3.12.

    python -m venv .venv
    .venv\Scripts\activate
    pip install -r requirements.txt

Copy `.env.example` to `.env` and fill in the model credentials. Any OpenAI-compatible endpoint works; the reference configuration uses Google's Gemini OpenAI-compatible API, with a vision model and a separate planner model.

    python -m pytest -q

Run a `software_loop` pass (no real printer):

    python -m gbac --software-loop --gcode fixtures/frames/00-neptune4pro-detect-under-extrude.gcode --guard-threshold 0.02 --max-layer 15

The dashboard:

    cd dashboard
    npm install
    npm run build

## Mock mode

Every agent has a scripted counterpart (`ScriptedVision`, `CannedPlanner`, `ScriptedGuard`) so the full pipeline can be exercised with no network, no API key and no printer. Mock mode pairs the scripted guard by design: the point of mock mode is to test the wiring, not the judgement.

## Evidence

`audit.jsonl` is the record. Each run is a directory containing the event stream, the rendered prompts, and the model metadata needed to reproduce any decision after the fact.

The claim this project makes is not that an agent can fix a print. It is that an agent can be built whose decisions you can audit, and whose refusals you can trust.
