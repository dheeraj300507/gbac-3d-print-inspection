"""Runtime configuration.

One module reads the environment. Every node takes a config object, so nothing
downstream of here calls os.environ.

Modes are fixed by the input-output contracts, and mean exactly this:

    mock    No network. Moonraker is the in-process stub transport. Reads and
            writes are recorded in memory and nothing leaves the process.
    dryrun  Real Moonraker, real reads, and every write is WITHHELD. Approved
            commands go to runs/<id>/proposed.jsonl for a person to apply.
            Nothing reaches gcode.script, print/resume or print/cancel.
    live           Real Moonraker, writes go out. Point MOONRAKER_URL at the simulator
                   on localhost:7125, or at the printer after the envelope is signed off.
    software_loop  Explicit opt-in only. Pairs MockTransport (no printer) with
                   RemoteVision and DifferenceVerifier.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

MODES = ("mock", "dryrun", "live", "software_loop", "serial")
PRINTERS = ("moonraker", "serial", "mock")

# PROVISIONAL per-region 3-step delta_roughness tolerance mapping from the 8x
# raster flow sweep (80 px/mm supersampled, box-downsampled to 10 px/mm).
# Invalidated by: real camera frames with real noise, or any change to
# SUPERSAMPLE_FACTOR, px_per_mm, or the bbox rule.
PROVISIONAL_VERIFY_TOLERANCE: dict[str, float | None] = {
    "top_left": 0.008932,
    "top_right": 0.008852,
    "bottom_left": 0.009214,
    "bottom_right": 0.009135,
    "center": 0.023405,
    "full": 0.013243,
}

# PROVISIONAL render-calibrated guard threshold (~4x margin either side between
# clean renders at 0.0053 full / 0.0018 center and -30% flow renders at
# 0.0537 full / 0.0876 center). Tested on renders only, not camera frames;
# the rasterizer draws at 10 px/mm, so it says nothing at all about a real camera.
PROVISIONAL_RENDER_GUARD_THRESHOLD: float = 0.02


class ConfigError(ValueError):
    """A configuration value is missing or out of range."""


@dataclass(frozen=True)
class Endpoint:
    """Moonraker REST base. The simulator publishes 7125 on localhost."""

    url: str = "http://127.0.0.1:7125"
    timeout_s: float = 5.0


@dataclass(frozen=True)
class CameraConfig:
    """One fixed top-down camera in v1.

    front_url is kept so the capture contract keeps its shape, and is null in
    v1: the current design carries a single top-down view.
    """

    top_url: str | None = None
    front_url: str | None = None
    settle_ms: int = 500
    width: int = 1920
    height: int = 1080


@dataclass(frozen=True)
class Job:
    """Job metadata, set once per print by the operator."""

    object_description: str
    filament: str
    layer_height_mm: float
    total_layers: int
    hotend_target_c: float
    bed_target_c: float
    part_bounds_mm: tuple[float, float, float, float] | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Job":
        missing = [
            key
            for key in (
                "object_description",
                "filament",
                "layer_height_mm",
                "total_layers",
                "hotend_target_c",
                "bed_target_c",
            )
            if key not in raw
        ]
        if missing:
            raise ConfigError(f"job file is missing {missing}")
        bounds = raw.get("part_bounds_mm")
        if bounds is not None:
            if len(bounds) != 4:
                raise ConfigError("part_bounds_mm must be [x_min, y_min, x_max, y_max]")
            bounds = tuple(float(v) for v in bounds)
        return cls(
            object_description=str(raw["object_description"]),
            filament=str(raw["filament"]),
            layer_height_mm=float(raw["layer_height_mm"]),
            total_layers=int(raw["total_layers"]),
            hotend_target_c=float(raw["hotend_target_c"]),
            bed_target_c=float(raw["bed_target_c"]),
            part_bounds_mm=bounds,
        )

    @classmethod
    def load(cls, path: str | Path) -> "Job":
        with open(path, "r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def to_dict(self) -> dict[str, Any]:
        return {
            "object_description": self.object_description,
            "filament": self.filament,
            "layer_height_mm": self.layer_height_mm,
            "total_layers": self.total_layers,
            "hotend_target_c": self.hotend_target_c,
            "bed_target_c": self.bed_target_c,
        }


@dataclass(frozen=True)
class ModelConfig:
    """OpenAI-compatible endpoint configuration for vision or planner."""

    base_url: str | None = None
    model: str = ""
    api_key: str | None = None
    timeout_s: float = 20.0
    max_tokens: int = 1024
    retries: int = 0

    def __post_init__(self) -> None:
        if self.timeout_s <= 0:
            raise ConfigError("model timeout_s must be positive")
        if self.max_tokens < 1:
            raise ConfigError("model max_tokens must be at least 1")
        if self.retries < 0:
            raise ConfigError("model retries must be non-negative")


@dataclass(frozen=True)
class RunConfig:
    mode: str = "mock"
    printer: str | None = None
    serial_port: str | None = None
    serial_baud: int = 250000
    serial_boot_drain_s: float = 3.0
    first_capture_layer: int = 3
    park_x: float | None = None
    park_y: float | None = None
    park_z: float | None = None
    park_retract_mm: float = 1.5
    park_standby_c: float = 190.0
    endpoint: Endpoint = field(default_factory=Endpoint)
    camera: CameraConfig = field(default_factory=CameraConfig)
    job: Job = field(
        default_factory=lambda: Job(
            object_description="30 mm calibration cube, grey PLA",
            filament="PLA",
            layer_height_mm=0.2,
            total_layers=250,
            hotend_target_c=205.0,
            bed_target_c=60.0,
        )
    )
    frames_dir: Path = Path("fixtures/frames")
    gcode_path: Path | None = None
    runs_dir: Path = Path("runs")
    envelope_path: Path = Path("configs/envelope.json")
    inspect_every_layers: int = 5
    fix_delay_layers: int = 5
    capture_retries: int = 2
    capture_retry_delay_s: float = 0.5
    verify_tolerance: dict[str, float | None] | float | None = field(
        default_factory=lambda: dict(PROVISIONAL_VERIFY_TOLERANCE)
    )
    guard_threshold: dict[str, float | None] | float | None = None
    software_loop: bool = False
    history_path: Path | None = None
    vision_model: str = ""
    planner_model: str = "qwen4-35b-a3b"
    llm_base_url: str | None = None
    vision: ModelConfig = field(
        default_factory=lambda: ModelConfig(model="", timeout_s=20.0)
    )
    planner: ModelConfig = field(
        default_factory=lambda: ModelConfig(
            model="qwen4-35b-a3b", timeout_s=20.0
        )
    )

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ConfigError(f"mode must be one of {MODES}, got {self.mode!r}")
        if self.printer is not None and self.printer not in PRINTERS:
            raise ConfigError(
                f"printer must be one of {PRINTERS}, got {self.printer!r}"
            )
        if self.serial_baud <= 0:
            raise ConfigError("serial_baud must be positive")
        if self.serial_boot_drain_s < 0:
            raise ConfigError("serial_boot_drain_s must be non-negative")
        if self.first_capture_layer < 1:
            raise ConfigError("first_capture_layer must be at least 1")
        if self.park_retract_mm < 0:
            raise ConfigError("park_retract_mm must be non-negative")
        if self.park_standby_c < 0:
            raise ConfigError("park_standby_c must be non-negative")
        if self.inspect_every_layers < 1:
            raise ConfigError("inspect_every_layers must be at least 1")
        if self.capture_retries < 0:
            raise ConfigError("capture_retries must be non-negative")
        if self.capture_retry_delay_s < 0:
            raise ConfigError("capture_retry_delay_s must be non-negative")

    @property
    def park_coords(self) -> tuple[float, float, float | None] | None:
        if self.park_x is not None and self.park_y is not None:
            return (self.park_x, self.park_y, self.park_z)
        return None

    @property
    def resolved_printer(self) -> str:
        """Selected printer backend, defaulting to today's mode-based behaviour."""
        if self.mode in ("mock", "software_loop"):
            return "mock"
        if self.mode == "serial":
            return "serial"
        if self.printer is not None:
            return self.printer
        return "moonraker"

    @property
    def withhold_writes(self) -> bool:
        """True when the executor may not touch a real printer."""
        return self.mode in ("mock", "dryrun", "software_loop")

    @property
    def is_provisional_tolerance(self) -> bool:
        """True while verify_tolerance is still the provisional 3-step mapping."""
        return self.verify_tolerance == PROVISIONAL_VERIFY_TOLERANCE

    @property
    def is_provisional_guard_threshold(self) -> bool:
        """True when guard_threshold is using the provisional render-only 0.02 value."""
        return self.guard_threshold == PROVISIONAL_RENDER_GUARD_THRESHOLD or (
            isinstance(self.guard_threshold, Mapping)
            and any(v == PROVISIONAL_RENDER_GUARD_THRESHOLD for v in self.guard_threshold.values())
        )

    def with_job(self, job: Job) -> "RunConfig":
        return replace(self, job=job)

    def with_mode(self, mode: str) -> "RunConfig":
        return replace(self, mode=mode)


def load_dotenv(path: str | Path = ".env") -> dict[str, str]:
    """Parse KEY=VALUE pairs from a .env file without mutating os.environ."""
    env_path = Path(path)
    if not env_path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        if key:
            values[key] = val
    return values


def load_env_file(path: str | Path = ".env") -> dict[str, str]:
    """Read KEY=VALUE lines from `path` into `os.environ` without overwriting existing keys."""
    values = load_dotenv(path)
    for key, val in values.items():
        if key not in os.environ:
            os.environ[key] = val
    return values


def _lookup(dotenv: Mapping[str, str], name: str, default: str = "") -> str:
    if name in os.environ:
        return os.environ[name].strip()
    return dotenv.get(name, default).strip()


def _env_float(dotenv: Mapping[str, str], name: str, default: float) -> float:
    raw = _lookup(dotenv, name)
    return float(raw) if raw else default


def _env_int(dotenv: Mapping[str, str], name: str, default: int) -> int:
    raw = _lookup(dotenv, name)
    return int(raw) if raw else default


def _env_path(dotenv: Mapping[str, str], name: str, default: str) -> Path:
    raw = _lookup(dotenv, name)
    return Path(raw) if raw else Path(default)


def _env_opt(dotenv: Mapping[str, str], name: str) -> str | None:
    raw = _lookup(dotenv, name)
    return raw or None


def parse_tolerance(raw: str | None) -> dict[str, float | None] | float | None:
    """Parse VERIFY_TOLERANCE as None, a per-region JSON mapping, or a scalar float."""
    if raw is None:
        return None
    text = raw.strip()
    if not text or text.lower() in ("none", "null"):
        return None
    if text.startswith("{"):
        from .verifier import REGIONS

        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise ConfigError(f"VERIFY_TOLERANCE is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ConfigError("VERIFY_TOLERANCE JSON must be an object mapping regions")
        out: dict[str, float | None] = {}
        for key, val in parsed.items():
            region = str(key)
            if region not in REGIONS:
                raise ConfigError(f"unknown region {region!r} in VERIFY_TOLERANCE")
            if val is None:
                out[region] = None
            else:
                fval = float(val)
                if fval < 0:
                    raise ConfigError(
                        f"VERIFY_TOLERANCE for {region!r} must be non-negative"
                    )
                out[region] = fval
        return out
    fval = float(text)
    if fval < 0:
        raise ConfigError("VERIFY_TOLERANCE must be non-negative")
    return fval


def from_env(env_file: str | Path | None = ".env") -> RunConfig:
    """Build a config from .env and os.environ. See .env.example for every name."""
    dotenv = load_dotenv(env_file) if env_file is not None else {}
    job_path = _env_path(dotenv, "JOB_FILE", "configs/job.example.json")
    job = Job.load(job_path) if job_path.exists() else RunConfig().job
    mode = _lookup(dotenv, "GBAC_MODE", "mock") or "mock"
    printer = _env_opt(dotenv, "GBAC_PRINTER")
    if "GBAC_MODE" in os.environ and "GBAC_PRINTER" not in os.environ:
        printer = None
    serial_port = _env_opt(dotenv, "GBAC_SERIAL_PORT")
    serial_baud = _env_int(dotenv, "GBAC_SERIAL_BAUD", 250000)
    serial_boot_drain_s = _env_float(dotenv, "GBAC_SERIAL_BOOT_DRAIN_S", 3.0)
    first_capture_layer = _env_int(dotenv, "GBAC_FIRST_CAPTURE_LAYER", 1)
    park_x_raw = _env_opt(dotenv, "GBAC_PARK_X")
    park_y_raw = _env_opt(dotenv, "GBAC_PARK_Y")
    park_z_raw = _env_opt(dotenv, "GBAC_PARK_Z")
    park_x = float(park_x_raw) if park_x_raw is not None else None
    park_y = float(park_y_raw) if park_y_raw is not None else None
    park_z = float(park_z_raw) if park_z_raw is not None else None
    park_retract_mm = _env_float(dotenv, "GBAC_PARK_RETRACT_MM", 1.5)
    park_standby_c = _env_float(dotenv, "GBAC_PARK_STANDBY_C", 190.0)
    raw_gcode = _lookup(dotenv, "GCODE_FILE")
    if "GCODE_FILE" in os.environ or "GCODE_FILE" in dotenv:
        if not raw_gcode or raw_gcode.lower() in ("none", "null"):
            gcode_path: Path | None = None
        else:
            gcode_path = Path(raw_gcode)
    elif mode == "mock":
        default_gcode = Path(__file__).resolve().parents[1] / "fixtures" / "frames" / "00-neptune4pro-detect-under-extrude.gcode"
        gcode_path = default_gcode if default_gcode.is_file() else None
    else:
        gcode_path = None
    tolerance = _env_opt(dotenv, "VERIFY_TOLERANCE")
    guard_threshold_raw = _env_opt(dotenv, "GUARD_THRESHOLD")
    llm_base_url = _env_opt(dotenv, "LLM_BASE_URL")
    vision_model = _lookup(dotenv, "VISION_MODEL", "")
    planner_model = _lookup(dotenv, "PLANNER_MODEL", "qwen4-35b-a3b") or "qwen4-35b-a3b"
    vision = ModelConfig(
        base_url=_env_opt(dotenv, "VISION_BASE_URL") or llm_base_url,
        model=vision_model,
        api_key=_env_opt(dotenv, "VISION_API_KEY"),
        timeout_s=_env_float(dotenv, "VISION_TIMEOUT_S", 20.0),
        max_tokens=_env_int(dotenv, "VISION_MAX_TOKENS", 1024),
        retries=_env_int(dotenv, "VISION_RETRIES", 0),
    )
    planner = ModelConfig(
        base_url=_env_opt(dotenv, "PLANNER_BASE_URL") or llm_base_url,
        model=planner_model,
        api_key=_env_opt(dotenv, "PLANNER_API_KEY"),
        timeout_s=_env_float(dotenv, "PLANNER_TIMEOUT_S", 20.0),
        max_tokens=_env_int(dotenv, "PLANNER_MAX_TOKENS", 1024),
        retries=_env_int(dotenv, "PLANNER_RETRIES", 0),
    )
    return RunConfig(
        mode=mode,
        printer=printer,
        serial_port=serial_port,
        serial_baud=serial_baud,
        serial_boot_drain_s=serial_boot_drain_s,
        first_capture_layer=first_capture_layer,
        park_x=park_x,
        park_y=park_y,
        park_z=park_z,
        park_retract_mm=park_retract_mm,
        park_standby_c=park_standby_c,
        endpoint=Endpoint(
            url=_lookup(dotenv, "MOONRAKER_URL", "http://127.0.0.1:7125")
            or "http://127.0.0.1:7125",
            timeout_s=_env_float(dotenv, "MOONRAKER_TIMEOUT_S", 5.0),
        ),
        camera=CameraConfig(
            top_url=_env_opt(dotenv, "CAMERA_TOP_URL"),
            front_url=_env_opt(dotenv, "CAMERA_FRONT_URL"),
            settle_ms=_env_int(dotenv, "CAMERA_SETTLE_MS", 500),
        ),
        job=job,
        frames_dir=_env_path(dotenv, "FRAMES_DIR", "fixtures/frames"),
        gcode_path=gcode_path,
        runs_dir=_env_path(dotenv, "RUNS_DIR", "runs"),
        envelope_path=_env_path(dotenv, "ENVELOPE_FILE", "configs/envelope.json"),
        inspect_every_layers=_env_int(dotenv, "INSPECT_EVERY_LAYERS", 5),
        fix_delay_layers=_env_int(dotenv, "FIX_DELAY_LAYERS", 5),
        capture_retries=_env_int(dotenv, "GBAC_CAPTURE_RETRIES", 2),
        capture_retry_delay_s=_env_float(dotenv, "GBAC_CAPTURE_RETRY_DELAY_S", 0.5),
        verify_tolerance=(
            parse_tolerance(tolerance)
            if tolerance is not None
            else dict(PROVISIONAL_VERIFY_TOLERANCE)
        ),
        guard_threshold=(
            parse_tolerance(guard_threshold_raw)
            if guard_threshold_raw is not None
            else None
        ),
        history_path=_env_opt(dotenv, "HISTORY_FILE")
        and Path(str(_env_opt(dotenv, "HISTORY_FILE"))),
        vision_model=vision_model,
        planner_model=planner_model,
        llm_base_url=llm_base_url,
        vision=vision,
        planner=planner,
    )
