"""Command line entry point: `python -m gbac`."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from .capture import FrameMissing
from .config import ConfigError, Job, from_env, parse_tolerance
from .moonraker import MoonrakerError
from .pipeline import Pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gbac",
        description=(
            "Run the defect loop. mock needs nothing, dryrun reads a real "
            "Moonraker and sends nothing, live sends."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("mock", "dryrun", "live", "software_loop", "serial"),
    )
    parser.add_argument("--port", default=None, help="serial port for --mode serial (e.g. COM8)")
    parser.add_argument("--baud", type=int, default=None, help="serial baud rate (default 250000)")
    parser.add_argument(
        "--print",
        dest="print_gcode",
        type=Path,
        default=None,
        help="G-code file to stream in serial mode",
    )
    parser.add_argument(
        "--software-loop",
        action="store_true",
        help="explicit opt-in required for software_loop mode (MockTransport + RemoteVision + DifferenceVerifier)",
    )
    parser.add_argument("--max-layer", type=int, default=None)
    parser.add_argument("--job", type=Path, help="job file, JSON")
    parser.add_argument("--envelope", type=Path, help="envelope file, JSON")
    parser.add_argument("--frames-dir", type=Path, help="replay frames folder")
    parser.add_argument("--gcode", type=Path, help="G-code file for rasterized frames")
    parser.add_argument("--runs-dir", type=Path, help="where runs are written")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--moonraker-url", default=None)
    parser.add_argument("--inspect-every", type=int, default=None)
    parser.add_argument(
        "--verify-tolerance",
        type=str,
        default=None,
        help="leave unset: the design has not fixed a tolerance (float or JSON region map)",
    )
    parser.add_argument(
        "--guard-threshold",
        type=str,
        default=None,
        help="leave unset: pre-execution measurement guard roughness threshold (float or JSON region map)",
    )
    return parser


def apply_args(config, args: argparse.Namespace):
    if getattr(args, "software_loop", False):
        if args.mode and args.mode != "software_loop":
            raise ConfigError(
                f"cannot combine --software-loop with --mode {args.mode!r}"
            )
        config = replace(
            config,
            mode="software_loop",
            software_loop=True,
            printer="mock",
            camera=replace(config.camera, top_url=None, front_url=None),
        )
    elif args.mode:
        if args.mode == "serial":
            config = replace(config, mode="serial", printer="serial")
        else:
            config = config.with_mode(args.mode)
    if config.mode == "software_loop" and not config.software_loop:
        raise ConfigError(
            "software_loop mode cannot be entered implicitly; pass --software-loop"
        )
    if getattr(args, "port", None):
        config = replace(config, serial_port=args.port)
    if getattr(args, "baud", None) is not None:
        config = replace(config, serial_baud=args.baud)
    print_gcode = getattr(args, "print_gcode", None)
    if print_gcode and args.gcode and Path(print_gcode) != Path(args.gcode):
        raise ConfigError("cannot combine --print and --gcode with different paths")
    if args.job:
        config = config.with_job(Job.load(args.job))
    if args.envelope:
        config = replace(config, envelope_path=args.envelope)
    if args.frames_dir:
        config = replace(config, frames_dir=args.frames_dir)
    if print_gcode:
        config = replace(config, gcode_path=print_gcode)
    elif args.gcode:
        config = replace(config, gcode_path=args.gcode)
    if args.runs_dir:
        config = replace(config, runs_dir=args.runs_dir)
    if args.moonraker_url:
        config = replace(
            config,
            endpoint=replace(config.endpoint, url=args.moonraker_url),
        )
    if args.inspect_every:
        config = replace(config, inspect_every_layers=args.inspect_every)
    if args.verify_tolerance is not None:
        config = replace(config, verify_tolerance=parse_tolerance(args.verify_tolerance))
    if args.guard_threshold is not None:
        config = replace(config, guard_threshold=parse_tolerance(args.guard_threshold))
    return config


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = apply_args(from_env(), args)
    except (ConfigError, OSError, ValueError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    try:
        pipeline = Pipeline.build(config, run_id=args.run_id)
        pipeline.preflight()
        summary = pipeline.run(args.max_layer)
    except (ConfigError, MoonrakerError, FrameMissing) as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        detail = getattr(exc, "execution_result", None)
        if (
            isinstance(detail, dict)
            and "lines_sent" in detail
            and "layer" in detail
        ):
            print(
                f"abort detail: lines_sent={detail.get('lines_sent')} "
                f"layer={detail.get('layer')} "
                f"last_reply={detail.get('last_reply')!r} "
                f"error={detail.get('error')!r}",
                file=sys.stderr,
            )
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0
