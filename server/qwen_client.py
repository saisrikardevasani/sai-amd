"""
Qwen API client — OpenAI-compatible wrapper for vLLM on AMD MI300X.
Handles both text (Qwen2.5) and vision (Qwen2-VL) calls with structured output.
"""
import asyncio
import logging
import os
from typing import Optional, Type, TypeVar

from openai import OpenAI
from pydantic import BaseModel

logger = logging.getLogger("sai.qwen")

T = TypeVar("T", bound=BaseModel)


def _require(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise RuntimeError(f"Required environment variable '{name}' is not set. Check your .env file.")
    return val


QWEN_BASE_URL = os.getenv("QWEN_BASE_URL", "http://localhost:8000/v1")
QWEN_API_KEY = _require("QWEN_API_KEY")
QWEN_TEXT_MODEL = os.getenv("QWEN_TEXT_MODEL", "Qwen/Qwen2.5-72B-Instruct")
QWEN_VISION_MODEL = os.getenv("QWEN_VISION_MODEL", "Qwen/Qwen2-VL-72B-Instruct")

# Fallback to OpenRouter if AMD endpoint unavailable
FALLBACK_BASE_URL = os.getenv("FALLBACK_BASE_URL", "")
FALLBACK_API_KEY = os.getenv("FALLBACK_API_KEY", "")
FALLBACK_TEXT_MODEL = os.getenv("FALLBACK_TEXT_MODEL", "qwen/qwen-2.5-72b-instruct")
FALLBACK_VISION_MODEL = os.getenv("FALLBACK_VISION_MODEL", "qwen/qwen2-vl-72b-instruct")


def _make_client(base_url: str, api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key, base_url=base_url)


_primary_client: Optional[OpenAI] = None
_fallback_client: Optional[OpenAI] = None


def _get_primary() -> OpenAI:
    global _primary_client
    if _primary_client is None:
        _primary_client = _make_client(QWEN_BASE_URL, QWEN_API_KEY)
    return _primary_client


def _get_fallback() -> Optional[OpenAI]:
    global _fallback_client
    if not FALLBACK_BASE_URL:
        return None
    if _fallback_client is None:
        _fallback_client = _make_client(FALLBACK_BASE_URL, FALLBACK_API_KEY)
    return _fallback_client


def _extract_json(raw: str) -> str:
    """Strip markdown fences and extract JSON object from raw model output."""
    raw = raw.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        raw = "\n".join(l for l in lines if not l.startswith("```")).strip()
    if not raw.startswith("{"):
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1:
            raw = raw[start: end + 1]
    return raw


def _call_structured_sync(
    client: OpenAI,
    model: str,
    messages: list[dict],
    response_model: Type[T],
    temperature: float = 0.0,
) -> T:
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            response_format={"type": "json_object"},
        )
    except Exception:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
        )

    raw = response.choices[0].message.content
    raw = _extract_json(raw)

    try:
        return response_model.model_validate_json(raw)
    except Exception as exc:
        raise ValueError(
            f"Pydantic validation failed for {response_model.__name__}: {exc} | raw={raw[:300]}"
        ) from exc


async def call_text(
    messages: list[dict],
    response_model: Type[T],
    temperature: float = 0.0,
) -> T:
    """Async structured text call — uses primary Qwen, falls back to FALLBACK_BASE_URL."""
    loop = asyncio.get_running_loop()

    async def _try(client: OpenAI, model: str) -> T:
        return await loop.run_in_executor(
            None,
            lambda: _call_structured_sync(client, model, messages, response_model, temperature),
        )

    try:
        return await _try(_get_primary(), QWEN_TEXT_MODEL)
    except Exception as exc:
        fb = _get_fallback()
        if fb is None:
            raise
        logger.warning(f"Primary Qwen failed ({exc}), trying fallback...")
        return await _try(fb, FALLBACK_TEXT_MODEL)


async def call_vision(
    messages: list[dict],
    image_b64: str,
    response_model: Type[T],
    temperature: float = 0.2,
    image_format: str = "png",
) -> T:
    """
    Async structured vision call with an inline base64 image.
    The image is injected as the last user message content block.
    """
    loop = asyncio.get_running_loop()

    vision_messages = list(messages)
    last = vision_messages[-1]
    if last["role"] == "user":
        content = last["content"]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        content = list(content) + [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/{image_format};base64,{image_b64}"
                },
            }
        ]
        vision_messages[-1] = {"role": "user", "content": content}

    async def _try(client: OpenAI, model: str) -> T:
        return await loop.run_in_executor(
            None,
            lambda: _call_structured_sync(
                client, model, vision_messages, response_model, temperature
            ),
        )

    try:
        return await _try(_get_primary(), QWEN_VISION_MODEL)
    except Exception as exc:
        fb = _get_fallback()
        if fb is None:
            raise
        logger.warning(f"Primary Qwen-VL failed ({exc}), trying fallback...")
        return await _try(fb, FALLBACK_VISION_MODEL)
