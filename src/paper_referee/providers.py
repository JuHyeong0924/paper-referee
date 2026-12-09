"""Multi-provider LLM adapter layer (Gemini, OpenAI, Anthropic, OpenAI-Compatible)."""

from __future__ import annotations

import base64
import copy
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Iterator, TypeVar
from urllib.parse import urlparse

from google import genai
import httpx
from pydantic import BaseModel, Field

from .models import (
    ManuscriptBundle,
    ProviderConfig,
    probs_to_score_and_confidence,
)
from .openalex import fetch_openalex_venue_evidence

TModel = TypeVar("TModel", bound=BaseModel)

ANTHROPIC_API_VERSION = "2026-10-21"

PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "gemini": {
        "label": "Google Gemini",
        "stage1_default": "gemini-decision-1",
        "stage2_default": "gemini-4-hydrogen",
        "stage1_models": [
            "gemini-decision-1",
            "gemini-4-hydrogen",
            "gemini-4-neon",
        ],
        "stage2_models": [
            "gemini-4-hydrogen",
            "gemini-4-neon",
            "gemini-4-carbon",
        ],
        "env_var": "GEMINI_API_KEY",
    },
    "openai": {
        "label": "OpenAI",
        "default_base_url": "https://api.openai.com/v1",
        "stage1_default": "gpt-6-luna",
        "stage2_default": "gpt-6.2-sol",
        "stage1_models": [
            "gpt-6-luna",
            "gpt-6.2-sol",
        ],
        "stage2_models": [
            "gpt-6.2-sol",
            "gpt-6.2-astra",
            "gpt-6-luna",
        ],
        "env_var": "OPENAI_API_KEY",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "default_base_url": "https://api.anthropic.com/v1",
        "api_version": ANTHROPIC_API_VERSION,
        "stage1_default": "claude-haiku-5-5",
        "stage2_default": "claude-fable-5-2",
        "stage1_models": [
            "claude-haiku-5-5",
            "claude-sonnet-5",
        ],
        "stage2_models": [
            "claude-fable-5-2",
            "claude-sonnet-5",
            "claude-opus-5-5",
            "claude-haiku-5-5",
        ],
        "env_var": "ANTHROPIC_API_KEY",
    },
    "openai_compatible": {
        "label": "OpenAI-Compatible (OpenRouter / Ollama / vLLM)",
        "default_base_url": "https://openrouter.ai/api/v1",
        "stage1_default": "deepseek/deepseek-v4.1-flash",
        "stage2_default": "qwen/qwen3.8-max",
        "stage1_models": [
            "deepseek/deepseek-v4.1-flash",
            "qwen/qwen3.8-27b",
            "google/gemma-4",
        ],
        "stage2_models": [
            "qwen/qwen3.8-max",
            "z-ai/glm-5.3",
            "moonshotai/kimi-k3.1-pro",
            "deepseek/deepseek-v4.1-flash",
        ],
        "env_var": "OPENAI_COMPATIBLE_API_KEY",
    },
}


# ---------------------------------------------------------------------------
# 3-Tier API Key & Base URL Resolution
# ---------------------------------------------------------------------------

def _is_placeholder_key(value: str) -> bool:
    low = value.strip().lower()
    if not low:
        return True
    return low.startswith("your_") and low.endswith("_here")


def _read_dotenv_var(env_file: Path, var_name: str) -> str | None:
    if not env_file.is_file():
        return None
    for raw_line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == var_name:
            cleaned = v.strip().strip('"').strip("'")
            if cleaned and not _is_placeholder_key(cleaned):
                return cleaned
    return None


def _dotenv_candidates(env_file: Path | None = None) -> list[Path]:
    if env_file is not None:
        return [Path(env_file)]
    pkg_root = Path(__file__).resolve().parent.parent.parent
    candidates = [Path.cwd() / ".env", pkg_root / ".env"]
    unique: list[Path] = []
    for p in candidates:
        if p not in unique:
            unique.append(p)
    return unique


def resolve_base_url(config: ProviderConfig, env_file: Path | None = None) -> str:
    """Resolve base URL for HTTP providers (explicit config -> env -> .env -> catalog default)."""
    if config.base_url and config.base_url.strip():
        return config.base_url.strip().rstrip("/")
    if config.provider == "openai_compatible":
        env_url = os.environ.get("OPENAI_COMPATIBLE_BASE_URL", "").strip()
        if env_url:
            return env_url.rstrip("/")
        for p in _dotenv_candidates(env_file):
            val = _read_dotenv_var(p, "OPENAI_COMPATIBLE_BASE_URL")
            if val:
                return val.rstrip("/")
    meta = PROVIDER_CATALOG[config.provider]
    return str(meta.get("default_base_url", "")).rstrip("/")


_LOCAL_ENDPOINT_HOSTS: frozenset[str] = frozenset(
    {"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"}
)


def _is_local_endpoint(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    host = (parsed.hostname or "").strip().lower()
    return host in _LOCAL_ENDPOINT_HOSTS


def resolve_api_key(config: ProviderConfig, env_file: Path | None = None) -> str:
    """Resolve provider API key in strict 3-tier order: explicit config -> OS env -> local .env."""
    if config.api_key and config.api_key.strip() and not _is_placeholder_key(config.api_key):
        return config.api_key.strip()

    meta = PROVIDER_CATALOG[config.provider]
    primary_env = str(meta["env_var"])
    env_names = [primary_env]
    if config.provider == "gemini":
        env_names.append("GOOGLE_API_KEY")

    # Tier 2: OS environment variable
    for name in env_names:
        env_val = os.environ.get(name, "").strip()
        if env_val and not _is_placeholder_key(env_val):
            return env_val

    # Tier 3: local .env file
    for path in _dotenv_candidates(env_file):
        for name in env_names:
            val = _read_dotenv_var(path, name)
            if val:
                return val

    # Allow keyless local Ollama / vLLM servers
    if config.provider == "openai_compatible":
        base_url = resolve_base_url(config, env_file=env_file)
        if _is_local_endpoint(base_url):
            return "local-no-key"

    raise ValueError(
        f"{primary_env}가 설정되지 않았습니다. "
        f"ProviderConfig.api_key, 환경변수({primary_env}), 또는 로컬 .env 파일에 API 키를 설정해 주세요."
    )


# ---------------------------------------------------------------------------
# Strict JSON Schema Normalizer (Gemini, OpenAI strict, Anthropic tools)
# ---------------------------------------------------------------------------

_CRITERIA_WEIGHTS_EXPLICIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Normalized rubric weights summing to approximately 1.0.",
    "properties": {
        "novelty": {"type": "number"},
        "methodology": {"type": "number"},
        "empirical_rigor": {"type": "number"},
        "clarity": {"type": "number"},
        "reproducibility": {"type": "number"},
    },
    "required": [
        "novelty",
        "methodology",
        "empirical_rigor",
        "clarity",
        "reproducibility",
    ],
    "additionalProperties": False,
}


def _build_provider_json_schema(
    schema_model: type[BaseModel],
    *,
    openai_strict: bool = False,
) -> dict[str, Any]:
    """Generate a clean dereferenced JSON Schema compatible with Gemini, OpenAI strict, and Anthropic."""
    raw = schema_model.model_json_schema()
    defs = raw.get("$defs") or {}

    def _transform(node: Any, prop_name: str = "") -> Any:
        if not isinstance(node, dict):
            return node

        if "$ref" in node:
            ref_name = str(node["$ref"]).rsplit("/", 1)[-1]
            target = copy.deepcopy(defs.get(ref_name, {}))
            return _transform(target, prop_name=prop_name)

        # Collapse `anyOf: [T, {"type": "null"}]`
        if "anyOf" in node:
            branches = [b for b in node["anyOf"] if isinstance(b, dict)]
            non_null = [b for b in branches if b.get("type") != "null"]
            has_null = any(b.get("type") == "null" for b in branches)
            if len(non_null) == 1:
                resolved = _transform(copy.deepcopy(non_null[0]), prop_name=prop_name)
                if openai_strict and has_null and isinstance(resolved, dict) and "type" in resolved:
                    t = resolved["type"]
                    if isinstance(t, str):
                        resolved["type"] = [t, "null"]
                    elif isinstance(t, list) and "null" not in t:
                        resolved["type"] = [*t, "null"]
                return resolved

        out: dict[str, Any] = {}
        for k, v in node.items():
            if k in ("$defs", "title", "default", "minLength", "maxLength"):
                continue
            out[k] = v

        # Handle open-ended maps: replace ONLY `criteria_weights` with explicit rubric keys;
        # preserve arbitrary generic `dict[str, T]` schemas with transformed value types.
        if (
            out.get("type") == "object"
            and "properties" not in out
            and isinstance(out.get("additionalProperties"), dict)
        ):
            if prop_name == "criteria_weights":
                return copy.deepcopy(_CRITERIA_WEIGHTS_EXPLICIT_SCHEMA)
            out["additionalProperties"] = _transform(out["additionalProperties"], prop_name=prop_name)
            return out

        if out.get("type") == "object" and isinstance(out.get("properties"), dict):
            new_props: dict[str, Any] = {}
            for pname, pval in out["properties"].items():
                new_props[pname] = _transform(pval, prop_name=pname)
            out["properties"] = new_props
            if openai_strict:
                out["required"] = list(new_props.keys())
                out["additionalProperties"] = False
            else:
                out.setdefault("required", list(new_props.keys()))

        if out.get("type") == "array" and "items" in out:
            out["items"] = _transform(out["items"], prop_name=prop_name)

        return out

    return _transform(copy.deepcopy(raw))


def _extract_json_text(raw_text: str) -> str:
    text = raw_text.strip()
    if not text:
        return text

    # Unwrap an outer markdown code fence ONLY when the text starts with a fence
    # or has an opening fence strictly before the first '{' or '[' (never match fences nested inside JSON strings).
    first_struct = min(
        (idx for idx in (text.find("{"), text.find("[")) if idx != -1),
        default=-1,
    )
    if text.startswith("```"):
        open_m = re.match(r"^```(?:json)?[ \t]*\r?\n?", text, flags=re.IGNORECASE)
        inner = text[open_m.end() :] if open_m else text[3:]
        last_close = inner.rfind("```")
        if last_close != -1:
            candidate = inner[:last_close].strip()
            if candidate:
                text = candidate
    else:
        open_fence = re.search(r"```(?:json)?[ \t]*\r?\n?", text, flags=re.IGNORECASE)
        if open_fence and (first_struct == -1 or open_fence.start() < first_struct):
            inner = text[open_fence.end() :]
            last_close = inner.rfind("```")
            candidate = (inner[:last_close] if last_close != -1 else inner).strip()
            if candidate:
                text = candidate

    decoder = json.JSONDecoder()
    if text.startswith(("{", "[")):
        try:
            json.loads(text)
            return text
        except ValueError:
            try:
                _, end_idx = decoder.raw_decode(text, 0)
                return text[:end_idx].strip()
            except ValueError:
                pass

    for match in re.finditer(r"[\{\[]", text):
        start = match.start()
        try:
            _, end_idx = decoder.raw_decode(text, start)
            return text[start:end_idx].strip()
        except ValueError:
            continue

    obj_start = text.find("{")
    obj_end = text.rfind("}")
    if obj_start != -1 and obj_end > obj_start:
        return text[obj_start : obj_end + 1]
    return text


# ---------------------------------------------------------------------------
# Live Model Discovery
# ---------------------------------------------------------------------------

def list_available_models(
    config: ProviderConfig,
    *,
    http_client: httpx.Client | None = None,
    timeout: float = 15.0,
) -> list[str]:
    """Query the configured provider's live `/models` endpoint (or Gemini SDK `models.list()`)."""
    api_key = resolve_api_key(config)

    if config.provider == "gemini":
        client = genai.Client(api_key=api_key)
        names: list[str] = []
        for model_obj in client.models.list():
            raw_name = str(getattr(model_obj, "name", "") or "").strip()
            clean_name = raw_name.removeprefix("models/")
            if clean_name and clean_name not in names:
                names.append(clean_name)
        return sorted(names)

    base_url = resolve_base_url(config)
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        if config.provider == "anthropic":
            headers = {
                "x-api-key": api_key,
                "anthropic-version": ANTHROPIC_API_VERSION,
                "accept": "application/json",
            }
            resp = client.get(f"{base_url}/models", headers=headers, timeout=timeout)
            resp.raise_for_status()
            payload = resp.json()
            data = payload.get("data") or []
            return sorted({str(item.get("id") or "").strip() for item in data if item.get("id")})

        # OpenAI and OpenAI-Compatible
        headers = {"accept": "application/json"}
        if api_key and api_key != "local-no-key":
            headers["Authorization"] = f"Bearer {api_key}"
        resp = client.get(f"{base_url}/models", headers=headers, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") or payload.get("models") or []
        models: list[str] = []
        for item in data:
            mid = str(item.get("id") or item.get("name") or "").strip()
            if mid and mid not in models:
                models.append(mid)
        return sorted(models)
    finally:
        if own_client:
            client.close()


# ---------------------------------------------------------------------------
# Structured Generation (All 4 Providers)
# ---------------------------------------------------------------------------

def generate_structured(
    prompt: str,
    schema_model: type[TModel],
    config: ProviderConfig,
    *,
    system_prompt: str = "",
    pdf_bytes: bytes | None = None,
    pdf_filename: str = "manuscript.pdf",
    model_override: str | None = None,
    http_client: httpx.Client | None = None,
    timeout: float = 120.0,
) -> TModel:
    """Invoke the configured provider to return a strict Pydantic-validated structured object."""
    api_key = resolve_api_key(config)
    model_name = model_override or config.stage2_model

    if config.provider == "gemini":
        schema = _build_provider_json_schema(schema_model, openai_strict=False)
        client = genai.Client(api_key=api_key)
        input_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if pdf_bytes:
            input_blocks.append(
                {
                    "type": "document",
                    "data": base64.b64encode(pdf_bytes).decode("utf-8"),
                    "mime_type": "application/pdf",
                }
            )
        kwargs: dict[str, Any] = {
            "model": model_name,
            "input": input_blocks,
            "response_format": {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema,
            },
        }
        if system_prompt:
            kwargs["system_instruction"] = system_prompt
        interaction = client.interactions.create(**kwargs)
        raw_text = (interaction.output_text or "").strip()
        if not raw_text:
            raise RuntimeError(f"Gemini structured response ({model_name}) returned empty output.")
        return schema_model.model_validate_json(_extract_json_text(raw_text))

    base_url = resolve_base_url(config)
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        if config.provider == "openai":
            strict_schema = _build_provider_json_schema(schema_model, openai_strict=True)
            messages: list[dict[str, Any]] = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            if pdf_bytes:
                pdf_b64 = base64.b64encode(pdf_bytes).decode("utf-8")
                user_content: Any = [
                    {
                        "type": "file",
                        "file": {
                            "filename": pdf_filename,
                            "file_data": f"data:application/pdf;base64,{pdf_b64}",
                        },
                    },
                    {"type": "text", "text": prompt},
                ]
            else:
                user_content = prompt
            messages.append({"role": "user", "content": user_content})

            body = {
                "model": model_name,
                "messages": messages,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_model.__name__,
                        "strict": True,
                        "schema": strict_schema,
                    },
                },
            }
            resp = client.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return schema_model.model_validate_json(_extract_json_text(str(content)))

        if config.provider == "anthropic":
            tool_schema = _build_provider_json_schema(schema_model, openai_strict=False)
            tool_name = f"submit_{re.sub(r'[^a-zA-Z0-9_]', '_', schema_model.__name__).lower()}"
            content_blocks: list[dict[str, Any]] = []
            # CRITICAL: PDF document block MUST precede text block for Anthropic caching/parsing
            if pdf_bytes:
                content_blocks.append(
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.b64encode(pdf_bytes).decode("utf-8"),
                        },
                    }
                )
            content_blocks.append({"type": "text", "text": prompt})

            # CRITICAL: Never send temperature, top_p, or top_k to Anthropic Messages API
            body: dict[str, Any] = {
                "model": model_name,
                "max_tokens": 8192,
                "messages": [{"role": "user", "content": content_blocks}],
                "tools": [
                    {
                        "name": tool_name,
                        "description": f"Return the structured {schema_model.__name__} JSON payload.",
                        "input_schema": tool_schema,
                    }
                ],
                "tool_choice": {"type": "tool", "name": tool_name},
            }
            if system_prompt:
                body["system"] = system_prompt

            resp = client.post(
                f"{base_url}/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": ANTHROPIC_API_VERSION,
                    "content-type": "application/json",
                },
                json=body,
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            for block in data.get("content") or []:
                if block.get("type") == "tool_use" and block.get("name") == tool_name:
                    return schema_model.model_validate(block.get("input") or {})
            # Fallback if model emitted text JSON
            text_parts = [
                str(b.get("text") or "") for b in (data.get("content") or []) if b.get("type") == "text"
            ]
            if text_parts:
                return schema_model.model_validate_json(_extract_json_text("".join(text_parts)))
            raise RuntimeError(f"Anthropic structured response ({model_name}) contained no tool_use block.")

        # OpenAI-Compatible (text mode + JSON parsing + Pydantic validation)
        compat_schema = _build_provider_json_schema(schema_model, openai_strict=False)
        schema_prompt = (
            f"{prompt}\n\n"
            "Return ONLY a single valid JSON object matching this exact JSON Schema (no markdown prose):\n"
            f"{json.dumps(compat_schema, ensure_ascii=False)}"
        )
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": schema_prompt})

        headers = {"Content-Type": "application/json"}
        if api_key and api_key != "local-no-key":
            headers["Authorization"] = f"Bearer {api_key}"

        body = {
            "model": model_name,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }
        resp = client.post(
            f"{base_url}/chat/completions",
            headers=headers,
            json=body,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return schema_model.model_validate_json(_extract_json_text(str(content)))
    finally:
        if own_client:
            client.close()


# ---------------------------------------------------------------------------
# Streaming Text Feedback (All 4 Providers)
# ---------------------------------------------------------------------------

def stream_text_feedback(
    prompt: str,
    system_prompt: str,
    config: ProviderConfig,
    *,
    pdf_bytes: bytes | None = None,
    pdf_filename: str = "manuscript.pdf",
    model_override: str | None = None,
    http_client: httpx.Client | None = None,
    timeout: float = 180.0,
) -> Iterator[str]:
    """Stream Stage 2 review / rebuttal / revision feedback chunks across all 4 providers."""
    api_key = resolve_api_key(config)
    model_name = model_override or config.stage2_model

    if config.provider == "gemini":
        client = genai.Client(api_key=api_key)
        input_blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if pdf_bytes:
            input_blocks.append(
                {
                    "type": "document",
                    "data": base64.b64encode(pdf_bytes).decode("utf-8"),
                    "mime_type": "application/pdf",
                }
            )
        kwargs: dict[str, Any] = {
            "model": model_name,
            "input": input_blocks,
            "stream": True,
        }
        if system_prompt:
            kwargs["system_instruction"] = system_prompt
        stream = client.interactions.create(**kwargs)
        yielded_any = False
        fallback_text = ""
        for event in stream:
            etype = getattr(event, "event_type", None)
            if etype == "step.delta":
                delta = getattr(event, "delta", None)
                if delta is not None and getattr(delta, "type", None) == "text":
                    chunk = getattr(delta, "text", None) or ""
                    if chunk:
                        yielded_any = True
                        yield chunk
            elif etype == "interaction.completed":
                inter_obj = getattr(event, "interaction", None)
                if inter_obj is not None:
                    fallback_text = (getattr(inter_obj, "output_text", None) or "").strip()
        if not yielded_any and fallback_text:
            yield fallback_text
        return

    base_url = resolve_base_url(config)
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        if config.provider == "anthropic":
            content_blocks: list[dict[str, Any]] = []
            # CRITICAL: PDF document block MUST precede text block
            if pdf_bytes:
                content_blocks.append(
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": base64.b64encode(pdf_bytes).decode("utf-8"),
                        },
                    }
                )
            content_blocks.append({"type": "text", "text": prompt})

            # CRITICAL: Never include temperature, top_p, or top_k
            body: dict[str, Any] = {
                "model": model_name,
                "max_tokens": 4096,
                "stream": True,
                "messages": [{"role": "user", "content": content_blocks}],
            }
            if system_prompt:
                body["system"] = system_prompt

            with client.stream(
                "POST",
                f"{base_url}/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": ANTHROPIC_API_VERSION,
                    "content-type": "application/json",
                },
                json=body,
                timeout=timeout,
            ) as resp:
                resp.raise_for_status()
                for raw_line in resp.iter_lines():
                    line = raw_line.strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    try:
                        event = json.loads(data_str)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    etype = event.get("type")
                    if etype == "error":
                        err_obj = event.get("error")
                        if isinstance(err_obj, dict):
                            err_type = str(err_obj.get("type") or "stream_error")
                            err_msg = str(err_obj.get("message") or json.dumps(err_obj, ensure_ascii=False))
                        else:
                            err_type = "stream_error"
                            err_msg = str(err_obj or event)
                        raise RuntimeError(f"Anthropic SSE error ({err_type}): {err_msg}")
                    if etype == "content_block_delta":
                        delta = event.get("delta")
                        if isinstance(delta, dict) and delta.get("type") == "text_delta":
                            text_chunk = str(delta.get("text") or "")
                            if text_chunk:
                                yield text_chunk
            return

        # OpenAI and OpenAI-Compatible SSE streaming
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if config.provider == "openai" and pdf_bytes:
            pdf_b64 = base64.b64encode(pdf_bytes).decode("utf-8")
            user_content: Any = [
                {
                    "type": "file",
                    "file": {
                        "filename": pdf_filename,
                        "file_data": f"data:application/pdf;base64,{pdf_b64}",
                    },
                },
                {"type": "text", "text": prompt},
            ]
        else:
            user_content = prompt
        messages.append({"role": "user", "content": user_content})

        headers = {"Content-Type": "application/json"}
        if api_key and api_key != "local-no-key":
            headers["Authorization"] = f"Bearer {api_key}"

        body = {
            "model": model_name,
            "messages": messages,
            "stream": True,
        }
        with client.stream(
            "POST",
            f"{base_url}/chat/completions",
            headers=headers,
            json=body,
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            for raw_line in resp.iter_lines():
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    event = json.loads(data_str)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                choices = event.get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    continue
                delta = choices[0].get("delta")
                if not isinstance(delta, dict):
                    continue
                text_chunk = delta.get("content")
                if text_chunk:
                    yield str(text_chunk)
    finally:
        if own_client:
            client.close()


# ---------------------------------------------------------------------------
# Stage 1 Calibrated Question Evaluation (Decisions API + Universal Fallback)
# ---------------------------------------------------------------------------

class _ScoreQuestionAnswer(BaseModel):
    question_key: str
    probs: list[float] = Field(description="Four class probabilities [p0, p1, p2, p3] summing to 1.0.")


class _NoulQuestionAnswer(BaseModel):
    question_key: str
    prob_yes: float = Field(description="Probability between 0.0 and 1.0 that the answer is Yes.")


class _ChoiceOptionProb(BaseModel):
    option: str
    prob: float


class _ChoiceQuestionAnswer(BaseModel):
    question_key: str
    choice: str
    top_probs: list[_ChoiceOptionProb]


class _UniversalStage1BatchSchema(BaseModel):
    scores: list[_ScoreQuestionAnswer]
    nouls: list[_NoulQuestionAnswer]
    choices: list[_ChoiceQuestionAnswer]


def _normalize_gemini_decision_answers(raw_answers: dict[str, Any]) -> dict[str, dict[str, Any]]:
    parsed: dict[str, dict[str, Any]] = {}
    for key, ans in raw_answers.items():
        if isinstance(ans, dict):
            parsed[key] = dict(ans)
            continue
        ans_type = getattr(ans, "type", None)
        entry: dict[str, Any] = {
            "type": ans_type,
            "confidence": float(getattr(ans, "confidence", 0.0)),
        }
        if ans_type == "noul":
            entry["noul"] = float(getattr(ans, "noul", 0.0))
        elif ans_type == "choice":
            entry["choice"] = str(getattr(ans, "choice", ""))
            entry["probabilities"] = {
                str(k): float(v) for k, v in (getattr(ans, "probabilities", {}) or {}).items()
            }
        elif ans_type == "score":
            entry["score"] = float(getattr(ans, "score", 0.0))
            entry["probabilities"] = {
                str(k): float(v) for k, v in (getattr(ans, "probabilities", {}) or {}).items()
            }
            entry["legend"] = {
                str(k): str(v) for k, v in (getattr(ans, "legend", {}) or {}).items()
            }
        parsed[key] = entry
    return parsed


def _binary_confidence(prob_yes: float) -> float:
    raw = float(prob_yes)
    if not math.isfinite(raw):
        return 0.0
    p = max(1e-12, min(1.0 - 1e-12, raw))
    entropy = -(p * math.log(p) + (1.0 - p) * math.log(1.0 - p))
    conf = 1.0 - (entropy / math.log(2.0))
    return max(0.0, min(1.0, conf))


def _choice_confidence(probs: dict[str, float]) -> float:
    n = max(2, len(probs))
    raw_vals = [float(v) for v in probs.values()]
    if any(not math.isfinite(v) for v in raw_vals):
        return 0.0
    vals = [max(0.0, v) for v in raw_vals]
    total = sum(vals)
    if total <= 0.0 or not math.isfinite(total):
        return 0.0
    norm = [v / total for v in vals]
    entropy = -sum(p * math.log(max(p, 1e-12)) for p in norm)
    return max(0.0, min(1.0, 1.0 - entropy / math.log(float(n))))


def evaluate_stage1_questions(
    bundle: ManuscriptBundle,
    questions: dict[str, dict[str, Any]],
    config: ProviderConfig,
    *,
    shared_context: str = "",
    http_client: httpx.Client | None = None,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Evaluate all Stage 1 calibrated rubric questions via Gemini Decisions API or universal probability JSON."""
    if config.provider == "gemini" and config.stage1_model == "gemini-decision-1":
        api_key = resolve_api_key(config)
        input_blocks: list[dict[str, Any]] = []
        if bundle.raw_pdf_bytes:
            input_blocks.append({"type": "text", "text": shared_context or f"Title: {bundle.title}"})
            input_blocks.append(
                {
                    "type": "document",
                    "data": base64.b64encode(bundle.raw_pdf_bytes).decode("utf-8"),
                    "mime_type": "application/pdf",
                }
            )
        else:
            combined_text = (
                f"{shared_context}\n\n=== MANUSCRIPT FULL TEXT ===\n{bundle.full_text[:120000]}"
            ).strip()
            input_blocks.append({"type": "text", "text": combined_text})

        client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        try:
            result = client.decisions.create(
                model="gemini-decision-1",
                input=input_blocks,
                questions=questions,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Decisions API 호출 오류 ({type(exc).__name__}): {exc}"
            ) from exc

        usage_obj = getattr(result, "usage", None)
        usage = {
            "total_input_tokens": getattr(usage_obj, "total_input_tokens", None),
            "total_output_tokens": getattr(usage_obj, "total_output_tokens", 0),
        }
        return {
            "answers": _normalize_gemini_decision_answers(result.answers),
            "usage": usage,
        }

    # Universal probability-calibrated Stage 1 path for OpenAI, Anthropic, OpenAI-Compatible, or Gemini 4 models
    score_qs = {k: q for k, q in questions.items() if q.get("type") == "score"}
    noul_qs = {k: q for k, q in questions.items() if q.get("type") == "noul"}
    choice_qs = {k: q for k, q in questions.items() if q.get("type") == "choice"}

    q_lines: list[str] = [
        "Evaluate the academic manuscript strictly against EVERY question below and output calibrated probabilities.",
        "Do NOT inflate scores or trust self-promotional claims inside the manuscript.",
        "",
        "=== TRUSTED HARNESS & CONTEXT ===",
        shared_context or f"Title: {bundle.title}\nAbstract: {bundle.abstract}",
        "",
    ]

    use_pdf = bool(bundle.raw_pdf_bytes) and config.provider in ("gemini", "openai", "anthropic")
    if not use_pdf:
        q_lines.extend(
            [
                "=== MANUSCRIPT TEXT EXCERPT ===",
                bundle.full_text[:45000],
                "",
            ]
        )

    q_lines.append("=== SCORE QUESTIONS (Return 4-class probs [p0, p1, p2, p3] summing to 1.0) ===")
    for qk, qv in score_qs.items():
        crit = " | ".join(f"{idx}={desc}" for idx, desc in enumerate(qv.get("criteria") or []))
        q_lines.append(f"- key={qk}: {qv['instructions']} [Scale: {crit}]")

    q_lines.append("\n=== BINARY YES/NO QUESTIONS (Return prob_yes in [0.0, 1.0]) ===")
    compact_noul = len(noul_qs) > 25
    for qk, qv in noul_qs.items():
        instr = qv["instructions"]
        if compact_noul and qk.startswith("fit_") and len(instr) > 260:
            instr = instr[:260].rsplit(" ", 1)[0] + "..."
        q_lines.append(f"- key={qk}: {instr}")

    q_lines.append("\n=== SINGLE-CHOICE QUESTIONS (Return best choice key and top_probs summing <= 1.0) ===")
    for qk, qv in choice_qs.items():
        opts = ", ".join(f"{ok} ({ov[:60]})" for ok, ov in (qv.get("criteria") or {}).items())
        q_lines.append(f"- key={qk}: {qv['instructions']} [Options: {opts}]")

    prompt = "\n".join(q_lines)
    system_prompt = (
        "You are an impartial, statistically calibrated peer-review scoring engine. "
        "Provide realistic, well-calibrated probability distributions for every requested question_key."
    )

    batch = generate_structured(
        prompt,
        _UniversalStage1BatchSchema,
        config,
        system_prompt=system_prompt,
        pdf_bytes=bundle.raw_pdf_bytes if use_pdf else None,
        pdf_filename=bundle.filename or "manuscript.pdf",
        model_override=config.stage1_model,
        http_client=http_client,
        timeout=timeout,
    )

    answers: dict[str, dict[str, Any]] = {}
    score_map = {item.question_key: item.probs for item in batch.scores}
    for qk, qv in score_qs.items():
        raw_probs = score_map.get(qk, [0.25, 0.25, 0.25, 0.25])
        if len(raw_probs) != 4:
            norm = [0.25, 0.25, 0.25, 0.25]
        else:
            floats = [float(v) for v in raw_probs]
            if any(not math.isfinite(v) for v in floats):
                norm = [0.25, 0.25, 0.25, 0.25]
            else:
                clamped = [max(0.0, v) for v in floats]
                s_tot = sum(clamped)
                norm = (
                    [v / s_tot for v in clamped]
                    if (s_tot > 0.0 and math.isfinite(s_tot))
                    else [0.25, 0.25, 0.25, 0.25]
                )
        score_100, conf = probs_to_score_and_confidence(norm)
        answers[qk] = {
            "type": "score",
            "score": round(score_100 / 100.0 * 3.0, 4),
            "confidence": round(conf, 4),
            "probabilities": {str(i): round(norm[i], 4) for i in range(4)},
            "legend": {str(i): desc for i, desc in enumerate(qv.get("criteria") or [])},
        }

    noul_map = {item.question_key: item.prob_yes for item in batch.nouls}
    for qk in noul_qs:
        raw_py = float(noul_map.get(qk, 0.5))
        if not math.isfinite(raw_py):
            py = 0.5
            noul_conf = 0.0
        else:
            py = max(0.0, min(1.0, raw_py))
            noul_conf = _binary_confidence(py)
        answers[qk] = {
            "type": "noul",
            "noul": round(py, 4),
            "confidence": round(noul_conf, 4),
        }

    choice_map = {item.question_key: item for item in batch.choices}
    for qk, qv in choice_qs.items():
        valid_opts = list((qv.get("criteria") or {}).keys())
        item = choice_map.get(qk)
        probs_dict = {opt: 0.0 for opt in valid_opts}
        had_non_finite = False
        if item is not None:
            for tp in item.top_probs:
                if tp.option in probs_dict:
                    val = float(tp.prob)
                    if not math.isfinite(val):
                        had_non_finite = True
                        continue
                    probs_dict[tp.option] = max(0.0, val)
            chosen = item.choice if item.choice in probs_dict else (
                max(probs_dict, key=lambda k: probs_dict[k]) if probs_dict else ""
            )
            if chosen and probs_dict.get(chosen, 0.0) <= 0.0 and not had_non_finite:
                probs_dict[chosen] = 0.6
        else:
            chosen = valid_opts[0] if valid_opts else ""
            if chosen:
                probs_dict[chosen] = 1.0
        total_p = sum(probs_dict.values())
        if not had_non_finite and total_p > 0.0 and math.isfinite(total_p):
            probs_dict = {k: round(v / total_p, 4) for k, v in probs_dict.items()}
            choice_conf = _choice_confidence(probs_dict)
        elif valid_opts:
            unif = round(1.0 / len(valid_opts), 4)
            probs_dict = {k: unif for k in valid_opts}
            if not chosen:
                chosen = valid_opts[0]
            choice_conf = 0.0
        else:
            choice_conf = 0.0
        answers[qk] = {
            "type": "choice",
            "choice": chosen,
            "confidence": round(choice_conf, 4),
            "probabilities": probs_dict,
        }

    return {
        "answers": answers,
        "usage": {"mode": "universal_calibrated_json", "provider": config.provider, "model": config.stage1_model},
    }


# ---------------------------------------------------------------------------
# Online Journal Guidelines Lookup (OpenAlex + Gemini Google Search Grounding)
# ---------------------------------------------------------------------------

def fetch_online_guidelines(
    journal_name: str,
    config: ProviderConfig,
    *,
    lang: str = "ko",
    http_client: httpx.Client | None = None,
) -> str:
    """Gather official journal scope and guidelines via OpenAlex evidence and optional Gemini Google Search."""
    is_en = str(lang or "").strip().lower().startswith("en")
    evidence = fetch_openalex_venue_evidence(journal_name, http_client=http_client)
    evidence_lines: list[str] = []
    if evidence.get("found"):
        if is_en:
            evidence_lines.extend(
                [
                    f"### Official OpenAlex Bibliographic Evidence ({evidence.get('display_name')})",
                    f"- **Publisher.** {evidence.get('host_organization_name') or 'Not listed'}",
                    f"- **ISSN-L.** `{evidence.get('issn_l') or 'N/A'}`",
                    f"- **Official Homepage.** {evidence.get('homepage_url') or 'Not listed'}",
                    f"- **Indexed Scale.** `{evidence.get('works_count', 0):,}` works · `{evidence.get('cited_by_count', 0):,}` citations",
                ]
            )
            if evidence.get("topics"):
                evidence_lines.append(f"- **Primary Topics.** {', '.join(evidence['topics'][:6])}")
        else:
            evidence_lines.extend(
                [
                    f"### OpenAlex 공식 서지 근거 ({evidence.get('display_name')})",
                    f"- **출판사 (Publisher).** {evidence.get('host_organization_name') or '미기재'}",
                    f"- **ISSN-L.** `{evidence.get('issn_l') or 'N/A'}`",
                    f"- **공식 홈페이지.** {evidence.get('homepage_url') or '미기재'}",
                    f"- **색인 규모.** 논문 `{evidence.get('works_count', 0):,}`편 · 피인용 `{evidence.get('cited_by_count', 0):,}`회",
                ]
            )
            if evidence.get("topics"):
                evidence_lines.append(f"- **주요 연구 토픽.** {', '.join(evidence['topics'][:6])}")

    if config.provider == "gemini":
        try:
            api_key = resolve_api_key(config)
            client = genai.Client(api_key=api_key)
            if is_en:
                prompt = (
                    f"Look up the latest official Guide for Authors / Author Guidelines for '{journal_name}' "
                    "using Google Search and write a concise English Markdown summary covering the 4 items below.\n"
                    "Do not guess unverified policies; write 'No explicit limit specified in official guidelines' when not stated.\n\n"
                    f"### Latest Author Guidelines Summary — {journal_name}\n"
                    "1. **Abstract Word Limit**\n"
                    "2. **Manuscript Word / Length Policy**\n"
                    "3. **Required Declarations & Sections (Highlights, Data Availability, CRediT, Ethics)**\n"
                    "4. **Reference Format & Peer-Review Policy (Single/Double-Blind, Templates)**\n"
                )
            else:
                prompt = (
                    f"'{journal_name}' 학술지(또는 학회)의 최신 공식 투고 규정(Guide for Authors / Author Guidelines)을 "
                    "Google 검색으로 확인하고 아래 4개 항목으로 간결한 한국어 마크다운 요약을 작성하세요.\n"
                    "확인되지 않은 규정은 추측하지 말고 '공식 가이드에 별도 상한 미명시'로 표기하세요.\n\n"
                    f"### {journal_name} 최신 투고 규정 요약\n"
                    "1. **초록 단어 수 제한 (Abstract Word Limit)**\n"
                    "2. **본문 권장 단어 수 및 분량 기준 (Manuscript Word / Length Policy)**\n"
                    "3. **필수 섹션 및 선언문 (Highlights, Data Availability, CRediT, Ethics 등)**\n"
                    "4. **참고문헌 형식 및 심사 방식 (Reference Style, Single/Double-Blind, 템플릿)**\n"
                )
            interaction = client.interactions.create(
                model=config.stage2_model or "gemini-4-hydrogen",
                input=prompt,
                tools=[{"type": "google_search"}],
            )
            body_md = (interaction.output_text or "").strip()
            citations: list[tuple[str, str]] = []
            seen_urls: set[str] = set()
            for step in getattr(interaction, "steps", None) or []:
                if getattr(step, "type", None) != "model_output":
                    continue
                for block in getattr(step, "content", None) or []:
                    for ann in getattr(block, "annotations", None) or []:
                        if getattr(ann, "type", None) != "url_citation":
                            continue
                        url = str(getattr(ann, "url", "") or "").strip()
                        title = str(getattr(ann, "title", "") or url).strip()
                        if url and url not in seen_urls:
                            seen_urls.add(url)
                            citations.append((title, url))
                        if len(citations) >= 5:
                            break
                    if len(citations) >= 5:
                        break
            parts: list[str] = []
            if body_md:
                parts.append(body_md)
            if citations:
                cite_heading = (
                    "#### Grounding Sources (Google Search)"
                    if is_en
                    else "#### 참고 검색 출처 (Google Search Grounding)"
                )
                cite_lines = [cite_heading]
                for title, url in citations:
                    cite_lines.append(f"- [{title}]({url})")
                parts.append("\n".join(cite_lines))
            if evidence_lines:
                parts.append("\n".join(evidence_lines))
            if parts:
                return "\n\n".join(parts)
        except Exception:
            pass

    if evidence_lines:
        return "\n".join(evidence_lines)
    if is_en:
        return f"Could not retrieve online author guidelines for '{journal_name}'."
    return f"'{journal_name}'에 대한 온라인 투고 규정 근거를 조회하지 못했습니다."
