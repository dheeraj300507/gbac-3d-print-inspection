"""OpenAI-compatible chat client using Python stdlib HTTP only.

Speaks `/v1/chat/completions` with `temperature=0`, `max_tokens`, optional Bearer
auth (omitted when API key is empty), configurable timeout and retries, and
`response_format` `json_schema` where supported, falling back to `json_object`
plus local `jsonschema` validation.
"""

from __future__ import annotations

import base64
import copy
import http.client
import json
import secrets
import socket
import urllib.error
import urllib.request
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator


class LLMError(RuntimeError):
    """The endpoint refused the call or returned something unusable."""


class LLMTimeoutError(LLMError):
    """The model endpoint did not reply within the configured timeout."""


class LLMHttpError(LLMError):
    """The model endpoint returned an HTTP error or could not be reached."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMParseError(LLMError):
    """The reply could not be parsed as an OpenAI JSON completion."""

    def __init__(self, message: str, *, raw_reply: str | None = None) -> None:
        super().__init__(message)
        self.raw_reply = raw_reply


class LLMSchemaError(LLMError):
    """The parsed JSON reply violated the expected JSON schema."""

    def __init__(self, message: str, *, raw_reply: str | None = None) -> None:
        super().__init__(message)
        self.raw_reply = raw_reply


def _completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1") or base.endswith("/openai"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def build_user_content(user_text: str, images: Sequence[bytes]) -> Any:
    """Build OpenAI user message content, attaching PNG or JPEG images when provided."""
    if not images:
        return user_text
    content: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    for blob in images:
        encoded = base64.b64encode(blob).decode("ascii")
        mime = "image/png" if blob.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}"},
            }
        )
    return content


def strip_markdown_fences(raw_reply: str) -> str:
    """Strip outer triple-backtick markdown fences only; never extract partial JSON from prose."""
    text = raw_reply.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text


def sanitize_request(body: dict[str, Any]) -> dict[str, Any]:
    """Copy a request payload with only inline image bytes omitted for audit logging."""
    cleaned = copy.deepcopy(body)
    for message in cleaned.get("messages", ()):
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "image_url"
                    and isinstance(part.get("image_url"), dict)
                ):
                    part["image_url"]["url"] = "<omitted_image_bytes>"
    return cleaned


def _validate_against_schema(
    payload: Any, schema: dict[str, Any], schema_name: str, *, raw_reply: str
) -> dict[str, Any]:
    Draft202012Validator.check_schema(schema)
    errors = sorted(
        Draft202012Validator(schema).iter_errors(payload),
        key=lambda e: list(e.path),
    )
    if errors:
        first = errors[0]
        where = "/".join(str(part) for part in first.path) or "<root>"
        raise LLMSchemaError(
            f"{schema_name}: {where}: {first.message}", raw_reply=raw_reply
        )
    return payload


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(
        exc.reason, (TimeoutError, socket.timeout)
    ):
        return True
    return "timed out" in str(exc).lower()


def _new_call_id() -> str:
    return f"call_{secrets.token_hex(8)}"


def _header_call_id(headers: Mapping[str, str] | None) -> str | None:
    if not headers:
        return None
    for name, val in headers.items():
        if name.lower() in ("x-request-id", "request-id") and str(val).strip():
            return str(val).strip()
    return None


class LLMClient:
    """Small OpenAI-compatible chat completions client over stdlib HTTP."""

    def __init__(
        self,
        base_url: str,
        model: str = "",
        *,
        api_key: str | None = None,
        timeout_s: float = 20.0,
        retries: int = 0,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError(f"timeout_s must be positive, got {timeout_s!r}")
        if retries < 0:
            raise ValueError(f"retries must be non-negative, got {retries!r}")
        self.base_url = base_url.rstrip("/")
        self.model = model
        cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
        self.api_key: str | None = cleaned_key or None
        self.timeout_s = float(timeout_s)
        self.retries = int(retries)
        self._force_json_object = False
        self.exchanges: list[dict[str, Any]] = []

    def pop_exchanges(self) -> list[dict[str, Any]]:
        """Return and clear recorded raw request/response audit entries."""
        drained = list(self.exchanges)
        self.exchanges.clear()
        return drained

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "OpenAI/Python",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _post_once(
        self, url: str, body: dict[str, Any]
    ) -> tuple[int, str, str | None]:
        payload = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload, headers=self._headers(), method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                status = int(resp.status)
                text = resp.read().decode("utf-8", errors="replace")
                req_id = _header_call_id(getattr(resp, "headers", None))
                return status, text, req_id
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            req_id = _header_call_id(getattr(exc, "headers", None))
            return int(exc.code), text, req_id
        except (TimeoutError, socket.timeout) as exc:
            raise LLMTimeoutError(
                f"POST {url} timed out after {self.timeout_s:g}s"
            ) from exc
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            if _is_timeout_exception(exc):
                raise LLMTimeoutError(
                    f"POST {url} timed out after {self.timeout_s:g}s"
                ) from exc
            raise LLMHttpError(f"POST {url} failed: {exc}") from exc

    def _post_with_retries(
        self, url: str, body: dict[str, Any]
    ) -> tuple[int, str, str | None]:
        attempts = 1 + self.retries
        last_exc: LLMError | None = None
        for attempt in range(attempts):
            try:
                status, text, req_id = self._post_once(url, body)
            except (LLMTimeoutError, LLMHttpError) as exc:
                cid = _new_call_id()
                self.exchanges.append(
                    {
                        "url": url,
                        "request": sanitize_request(body),
                        "status_code": getattr(exc, "status_code", None),
                        "raw_response": None,
                        "response_id": cid,
                        "call_id": cid,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                last_exc = exc
                if attempt + 1 < attempts:
                    continue
                raise

            if status >= 500 and attempt + 1 < attempts:
                cid = req_id or _new_call_id()
                self.exchanges.append(
                    {
                        "url": url,
                        "request": sanitize_request(body),
                        "status_code": status,
                        "raw_response": text,
                        "response_id": cid,
                        "call_id": cid,
                        "error": f"LLMHttpError: {status}",
                    }
                )
                continue
            return status, text, req_id
        assert last_exc is not None
        raise last_exc

    def chat_json(
        self,
        *,
        model: str | None = None,
        system_prompt: str,
        user_text: str = "",
        messages: Sequence[dict[str, Any]] | None = None,
        schema: dict[str, Any],
        schema_name: str,
        images: Sequence[bytes] = (),
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> dict[str, Any]:
        model_name = model or self.model
        if not model_name:
            raise ValueError("model name is required")
        url = _completions_url(self.base_url)

        if messages is not None:
            msg_list = list(messages)
        else:
            msg_list = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": build_user_content(user_text, images)},
            ]

        response_format: dict[str, Any] = (
            {"type": "json_object"}
            if self._force_json_object
            else {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "schema": schema,
                    "strict": True,
                },
            }
        )
        body: dict[str, Any] = {
            "model": model_name,
            "messages": msg_list,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": response_format,
        }

        status, raw_text, req_id = self._post_with_retries(url, body)
        used_body = body
        if not self._force_json_object and status in (400, 422):
            cid = req_id or _new_call_id()
            self.exchanges.append(
                {
                    "url": url,
                    "request": sanitize_request(body),
                    "status_code": status,
                    "raw_response": raw_text,
                    "response_id": cid,
                    "call_id": cid,
                    "error": f"LLMHttpError: {status} (retrying with json_object)",
                }
            )
            fallback_body = {**body, "response_format": {"type": "json_object"}}
            status, raw_text, req_id = self._post_with_retries(url, fallback_body)
            used_body = fallback_body
            if status < 400:
                self._force_json_object = True

        cid = req_id or _new_call_id()
        exchange: dict[str, Any] = {
            "url": url,
            "request": sanitize_request(used_body),
            "status_code": status,
            "raw_response": raw_text,
            "response_id": cid,
            "call_id": cid,
            "error": None,
        }
        self.exchanges.append(exchange)

        if status >= 400:
            err_msg = f"{status}: {raw_text[:300]}"
            exchange["error"] = f"LLMHttpError: {err_msg}"
            raise LLMHttpError(err_msg, status_code=status)

        try:
            outer = json.loads(raw_text)
        except ValueError as exc:
            err_msg = f"unreadable HTTP JSON reply: {exc}"
            exchange["error"] = f"LLMParseError: {err_msg}"
            raise LLMParseError(err_msg, raw_reply=raw_text) from exc
        if isinstance(outer, dict) and outer.get("id"):
            exchange["response_id"] = str(outer["id"])
            exchange["call_id"] = str(outer["id"])

        try:
            choices = outer["choices"]
            reply = choices[0]["message"]["content"]
        except (TypeError, KeyError, IndexError) as exc:
            err_msg = f"unreadable completion payload: {exc}"
            exchange["error"] = f"LLMParseError: {err_msg}"
            raise LLMParseError(err_msg, raw_reply=raw_text) from exc

        if not isinstance(reply, str):
            err_msg = (
                f"completion content must be a JSON string, got {type(reply).__name__}"
            )
            exchange["error"] = f"LLMParseError: {err_msg}"
            raise LLMParseError(err_msg, raw_reply=raw_text)

        cleaned_reply = strip_markdown_fences(reply)
        try:
            parsed = json.loads(cleaned_reply)
        except ValueError as exc:
            err_msg = f"reply was not JSON: {reply[:200]!r}"
            exchange["error"] = f"LLMParseError: {err_msg}"
            raise LLMParseError(err_msg, raw_reply=reply) from exc

        try:
            return _validate_against_schema(
                parsed, schema, schema_name, raw_reply=reply
            )
        except LLMSchemaError as exc:
            exchange["error"] = f"LLMSchemaError: {exc}"
            raise
