"""Node 2, vision analysis.

Defines the `VisionSource` protocol and three explicit implementations:

  ScriptedVision  replays canned fixtures from fixtures/canned_vision.json (source: "scripted").
  NoVision        fail-closed stub used when no model is configured (status: "not_configured").
  RemoteVision    calls an OpenAI-compatible chat-completions endpoint via stdlib urllib
                  (source: "remote").

Every VisionResult records its `source`, `status`, `model`, and rendered `prompt`
so audit logs always state what was asked and whether a model inspected the pixels.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol

from PIL import Image

from . import contracts
from .config import ConfigError, ModelConfig, from_env, load_env_file
from .llm import (
    LLMClient,
    LLMError,
    LLMHttpError,
    LLMParseError,
    LLMSchemaError,
    LLMTimeoutError,
    build_user_content,
)

BASELINE_VISION_SYSTEM_PROMPT = """You are inspecting the top surface of a 3D printed part.
Evidence first, then class, then severity, then confidence.
Return a single JSON object matching the VisionReport schema with assessable, primary_class,
also_visible, severity, confidence, region, location, evidence, hypotheses, temporal,
image_limits, and summary.
Allowed primary_class values: clean, under_extrusion, over_extrusion, stringing_oozing,
warping_detachment, layer_shift, nozzle_blob_scar, spaghetti, unassessable.
Allowed confidence values: high, medium, low.
Allowed severity values: none, minor, moderate, severe.
Allowed region values: top_left, top_right, bottom_left, bottom_right, center, full.
If the surface cannot be judged (blurred, blocked, badly lit, not visible), answer
assessable false and primary_class unassessable.
You never guess a layer number and you never claim a correction worked.
Return only the JSON object."""

MEASURE_FIRST_VISION_SYSTEM_PROMPT = """You are inspecting the top surface of a 3D printed part.
Measure before classifying:
1. Examine the extruded lines inside the printed part footprint and the dark empty background visible between adjacent extrusion lines.
2. Estimate what percentage (0% to 100%) of the part's top surface interior is dark background gap between extrusion lines.
3. Record that measurement as the first entry of "evidence" in the form "dark_gap_pct: <number>%" (for example "dark_gap_pct: 12%"), before any interpretation.
4. Then classify primary_class, severity, and confidence from the measured gap percentage and path continuity.
Return a single JSON object matching the VisionReport schema with assessable, primary_class,
also_visible, severity, confidence, region, location, evidence, hypotheses, temporal,
image_limits, and summary.
Allowed primary_class values: clean, under_extrusion, over_extrusion, stringing_oozing,
warping_detachment, layer_shift, nozzle_blob_scar, spaghetti, unassessable.
Allowed confidence values: high, medium, low.
Allowed severity values: none, minor, moderate, severe.
Allowed region values: top_left, top_right, bottom_left, bottom_right, center, full.
If the surface cannot be judged (blurred, blocked, badly lit, not visible), answer
assessable false and primary_class unassessable.
You never guess a layer number and you never claim a correction worked.
Return only the JSON object."""

VISION_SYSTEM_PROMPT = BASELINE_VISION_SYSTEM_PROMPT


@dataclass(frozen=True)
class VisionResult:
    layer: int
    report: dict[str, Any]
    parse_ok: bool
    parse_error: str | None
    model: str
    prompt_hash: str
    latency_ms: int
    images_ref: str
    failure_reason: str | None = None
    source: str = "scripted"
    status: str = "ok"
    prompt: str | None = None
    error: str | None = None
    job_context: bool | None = None
    call_id: str | None = None

    @property
    def assessable(self) -> bool:
        return bool(self.parse_ok and self.report.get("assessable"))

    @property
    def primary_class(self) -> str | None:
        return self.report.get("primary_class") if self.parse_ok else None

    @property
    def severity(self) -> str | None:
        return self.report.get("severity") if self.parse_ok else None

    @property
    def confidence(self) -> str | None:
        return self.report.get("confidence") if self.parse_ok else None

    @property
    def region(self) -> str | None:
        return self.report.get("region") if self.parse_ok else None

    @property
    def summary(self) -> str:
        return str(self.report.get("summary", "")) if self.parse_ok else ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "report": self.report,
            "parse_ok": self.parse_ok,
            "parse_error": self.parse_error,
            "model": self.model,
            "prompt_hash": self.prompt_hash,
            "latency_ms": self.latency_ms,
            "images_ref": self.images_ref,
            "failure_reason": self.failure_reason,
            "source": self.source,
            "status": self.status,
            "prompt": self.prompt,
            "error": self.error,
            "job_context": self.job_context,
            "call_id": self.call_id,
        }


class VisionSource(Protocol):
    source: str

    def inspect(
        self, image_bytes: bytes, context: Mapping[str, Any] | Any = None
    ) -> VisionResult:
        """Inspect one layer image and return a VisionResult."""
        ...


def _context_fields(context: Any) -> tuple[int, Any, str]:
    if isinstance(context, Mapping):
        layer = int(context.get("layer", 0) or 0)
        job = context.get("job")
        images_ref = str(context.get("images_ref") or f"state.captures[{layer}]")
        return layer, job, images_ref
    layer = int(getattr(context, "layer", 0) or 0)
    job = getattr(context, "job", None)
    images_ref = str(getattr(context, "images_ref", f"state.captures[{layer}]"))
    return layer, job, images_ref


def render_vision_prompt(
    context: Any = None, *, system_prompt: str | None = None
) -> tuple[str, str]:
    """Render deterministic pixels-only user prompt and combined audit prompt text.

    Job metadata (object_description, filament, targets, layer dimensions) is
    always excluded on the vision path so classification sees pixels only.
    """
    sys_prompt = system_prompt if system_prompt is not None else VISION_SYSTEM_PROMPT
    user_text = json.dumps(
        {
            "job": {},
            "note": "Classify defect class and confidence as JSON only. The layer is attached by code.",
        }
    )
    rendered = f"[SYSTEM]\n{sys_prompt}\n\n[USER]\n{user_text}"
    return user_text, rendered


def prepare_vision_image(image_bytes: bytes, *, max_edge_px: int = 1024) -> bytes:
    """Encode decodable images as PNG and scale down when long edge > `max_edge_px`."""
    if not image_bytes:
        return b""
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
            out = img
            if max(w, h) > max_edge_px:
                out = img.copy()
                out.thumbnail((max_edge_px, max_edge_px), Image.Resampling.LANCZOS)
            elif image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                return image_bytes
            buf = io.BytesIO()
            out.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return image_bytes


class ScriptedVision:
    """Fixture-driven stand-in. Deterministic, no model, no pixels."""

    source = "scripted"
    model = "canned"

    def __init__(self, fixture: str | Path) -> None:
        with open(fixture, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.default: dict[str, Any] = data["default"]
        self.by_layer: dict[str, dict[str, Any]] = {
            str(k): v for k, v in data.get("by_layer", {}).items()
        }

    def report_for(self, layer: int) -> dict[str, Any]:
        return self.by_layer.get(str(layer), self.default)

    def inspect(
        self, image_bytes: bytes, context: Mapping[str, Any] | Any = None
    ) -> VisionResult:
        started = time.perf_counter()
        layer, _job, images_ref = _context_fields(context)
        report = self.report_for(layer)
        error = contracts.check(contracts.VISION_REPORT, report)
        latency_ms = int((time.perf_counter() - started) * 1000)
        return VisionResult(
            layer=layer,
            report=report,
            parse_ok=error is None,
            parse_error=error,
            model=self.model,
            prompt_hash="sha256:canned",
            latency_ms=latency_ms,
            images_ref=images_ref,
            source=self.source,
            status="ok" if error is None else "vision_unparseable",
            prompt=None,
            error=error,
        )

    def analyse(self, bundle: Any, job: Any = None) -> VisionResult:
        return self.inspect(
            getattr(bundle, "top_bytes", b""),
            {
                "layer": bundle.layer,
                "job": job,
                "images_ref": f"state.captures[{bundle.layer}]",
            },
        )


CannedVision = ScriptedVision


class NoVision:
    """Fail-closed vision implementation used when no vision model is configured."""

    source = "not_configured"
    model = "none"

    def inspect(
        self, image_bytes: bytes, context: Mapping[str, Any] | Any = None
    ) -> VisionResult:
        layer, _job, images_ref = _context_fields(context)
        msg = "no vision model configured"
        return VisionResult(
            layer=layer,
            report={},
            parse_ok=False,
            parse_error=msg,
            model=self.model,
            prompt_hash="sha256:none",
            latency_ms=0,
            images_ref=images_ref,
            failure_reason="vision_not_configured",
            source=self.source,
            status="not_configured",
            prompt=None,
            error=msg,
        )

    def analyse(self, bundle: Any, job: Any = None) -> VisionResult:
        return self.inspect(
            getattr(bundle, "top_bytes", b""),
            {
                "layer": bundle.layer,
                "job": job,
                "images_ref": f"state.captures[{bundle.layer}]",
            },
        )


class RemoteVision:
    """OpenAI-compatible remote vision model via stdlib urllib HTTP."""

    source = "remote"

    def __init__(
        self,
        client: LLMClient,
        model: str,
        *,
        max_tokens: int = 1024,
        repair_attempts: int = 0,
        system_prompt: str | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.max_tokens = max_tokens
        self.repair_attempts = max(0, int(repair_attempts))
        self.system_prompt = (
            system_prompt if system_prompt is not None else VISION_SYSTEM_PROMPT
        )

    @classmethod
    def from_config(
        cls, config: ModelConfig, *, repair_attempts: int = 0
    ) -> "RemoteVision":
        if not config.base_url:
            raise ConfigError("VISION_BASE_URL is required for RemoteVision")
        if not config.model:
            raise ConfigError("VISION_MODEL is required for RemoteVision")
        client = LLMClient(
            config.base_url,
            config.model,
            api_key=config.api_key,
            timeout_s=config.timeout_s,
            retries=config.retries,
        )
        return cls(
            client,
            config.model,
            max_tokens=config.max_tokens,
            repair_attempts=repair_attempts,
        )

    @classmethod
    def from_env(
        cls, env_file: str | Path | None = ".env", *, repair_attempts: int = 0
    ) -> "RemoteVision":
        if env_file is not None and Path(env_file) == Path(".env"):
            load_env_file(env_file)
        cfg = from_env(env_file).vision
        base_url = os.environ.get("VISION_BASE_URL", "").strip() or cfg.base_url
        model = os.environ.get("VISION_MODEL", "").strip() or cfg.model
        api_key = os.environ.get("VISION_API_KEY", "").strip() or cfg.api_key
        return cls.from_config(
            ModelConfig(
                base_url=base_url,
                model=model,
                api_key=api_key,
                timeout_s=cfg.timeout_s,
                max_tokens=cfg.max_tokens,
                retries=cfg.retries,
            ),
            repair_attempts=repair_attempts,
        )

    def inspect(
        self, image_bytes: bytes, context: Mapping[str, Any] | Any = None
    ) -> VisionResult:
        started = time.perf_counter()
        layer, _job, images_ref = _context_fields(context)
        extra_images = (
            list(context.get("extra_images", ()))
            if isinstance(context, Mapping)
            else []
        )
        raw_images = [image_bytes, *extra_images]
        images = [prepare_vision_image(blob) for blob in raw_images if blob]

        user_text, rendered_prompt = render_vision_prompt(
            context, system_prompt=self.system_prompt
        )
        prompt_hash = (
            "sha256:" + hashlib.sha256(rendered_prompt.encode("utf-8")).hexdigest()[:16]
        )
        if not images:
            msg = "vision_no_frame: no frame image bytes provided"
            return VisionResult(
                layer=layer,
                report={},
                parse_ok=False,
                parse_error=msg,
                model=self.model,
                prompt_hash=prompt_hash,
                latency_ms=int((time.perf_counter() - started) * 1000),
                images_ref=images_ref,
                failure_reason="vision_no_frame",
                source=self.source,
                status="vision_no_frame",
                prompt=rendered_prompt,
                error=msg,
                job_context=False,
                call_id=None,
            )
        schema = contracts.load_schema(contracts.VISION_REPORT)
        parse_error: str | None = None
        failure_reason: str | None = None
        status = "ok"
        report: dict[str, Any] = {}

        try:
            report = self.client.chat_json(
                model=self.model,
                system_prompt=self.system_prompt,
                user_text=user_text,
                schema=schema,
                schema_name="VisionReport",
                images=images,
                temperature=0.0,
                max_tokens=self.max_tokens,
            )
            contracts.validate(contracts.VISION_REPORT, report)
        except LLMTimeoutError as exc:
            report = {}
            status = "vision_failed"
            failure_reason = "vision_timeout"
            parse_error = f"{failure_reason}: {exc}"
        except LLMHttpError as exc:
            report = {}
            status = "vision_failed"
            failure_reason = "vision_http_error"
            parse_error = f"{failure_reason}: {exc}"
        except (LLMParseError, LLMSchemaError, contracts.ContractError) as first_exc:
            if self.repair_attempts <= 0:
                report = {}
                status = "vision_unparseable"
                failure_reason = "vision_unparseable"
                parse_error = f"{failure_reason}: {type(first_exc).__name__}: {first_exc}"
            else:
                raw_output = getattr(first_exc, "raw_reply", None) or ""
                repair_messages = [
                    {"role": "system", "content": self.system_prompt},
                    {"role": "user", "content": build_user_content(user_text, images)},
                    {"role": "assistant", "content": raw_output},
                    {
                        "role": "user",
                        "content": (
                            f"Your previous response failed validation ({first_exc}). "
                            f"Raw output was:\n{raw_output}\n"
                            "Return a single corrected JSON object matching VisionReport only."
                        ),
                    },
                ]
                try:
                    report = self.client.chat_json(
                        model=self.model,
                        system_prompt=self.system_prompt,
                        messages=repair_messages,
                        schema=schema,
                        schema_name="VisionReport",
                        temperature=0.0,
                        max_tokens=self.max_tokens,
                    )
                    contracts.validate(contracts.VISION_REPORT, report)
                except LLMTimeoutError as exc:
                    report = {}
                    status = "vision_failed"
                    failure_reason = "vision_timeout"
                    parse_error = f"{failure_reason}: {exc}"
                except LLMHttpError as exc:
                    report = {}
                    status = "vision_failed"
                    failure_reason = "vision_http_error"
                    parse_error = f"{failure_reason}: {exc}"
                except (LLMError, contracts.ContractError) as repair_exc:
                    report = {}
                    status = "vision_unparseable"
                    failure_reason = "vision_repair_failed"
                    parse_error = (
                        f"{failure_reason}: {type(repair_exc).__name__}: {repair_exc}"
                    )

        exchanges = getattr(self.client, "exchanges", None)
        call_id: str | None = None
        if isinstance(exchanges, list) and exchanges:
            last_ex = exchanges[-1]
            if isinstance(last_ex, Mapping):
                raw_id = last_ex.get("call_id") or last_ex.get("response_id")
                if raw_id:
                    call_id = str(raw_id)
        if call_id is None:
            call_id = f"call_{secrets.token_hex(8)}"

        return VisionResult(
            layer=layer,
            report=report,
            parse_ok=parse_error is None,
            parse_error=parse_error,
            model=self.model,
            prompt_hash=prompt_hash,
            latency_ms=int((time.perf_counter() - started) * 1000),
            images_ref=images_ref,
            failure_reason=failure_reason,
            source=self.source,
            status=status,
            prompt=rendered_prompt,
            error=parse_error,
            job_context=False,
            call_id=call_id,
        )

    def analyse(self, bundle: Any, job: Any = None) -> VisionResult:
        del job  # Vision sees pixels only; planner keeps job metadata.
        extra = [bundle.front_bytes] if getattr(bundle, "front_bytes", b"") else []
        return self.inspect(
            getattr(bundle, "top_bytes", b""),
            {
                "layer": bundle.layer,
                "images_ref": f"state.captures[{bundle.layer}]",
                "extra_images": extra,
            },
        )


class HttpVision(RemoteVision):
    """Legacy Phase 5 alias enabling 1 repair retry by default."""

    def __init__(
        self, client: LLMClient, model: str, *, max_tokens: int = 1024
    ) -> None:
        super().__init__(client, model, max_tokens=max_tokens, repair_attempts=1)

    @classmethod
    def from_config(cls, config: ModelConfig) -> "HttpVision":
        base = RemoteVision.from_config(config, repair_attempts=1)
        return cls(base.client, base.model, max_tokens=base.max_tokens)

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> "HttpVision":
        base = RemoteVision.from_env(env_file, repair_attempts=1)
        return cls(base.client, base.model, max_tokens=base.max_tokens)
