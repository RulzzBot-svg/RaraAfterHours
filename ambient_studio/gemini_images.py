"""Generate a 16:9 cozy scene with the Gemini image API."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path

from ambient_studio.envfile import require_env


class GeminiError(RuntimeError):
    pass


def generate_scene(
    prompt: str,
    destination: Path,
    *,
    model: str = "gemini-3.1-flash-image",
    aspect_ratio: str = "16:9",
    image_size: str = "2K",
) -> Path:
    api_key = require_env("GEMINI_API_KEY")
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseModalities": ["TEXT", "IMAGE"],
            "imageConfig": {
                "aspectRatio": aspect_ratio,
                "imageSize": image_size,
            },
        },
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise GeminiError(f"Gemini image request failed ({exc.code}): {detail[-1500:]}") from exc
    except urllib.error.URLError as exc:
        raise GeminiError(f"Could not reach Gemini: {exc.reason}") from exc

    image_bytes = extract_image_bytes(body)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(image_bytes)
    return destination


def extract_image_bytes(body: dict) -> bytes:
    candidates = body.get("candidates") or []
    if not candidates:
        raise GeminiError(f"Gemini returned no image candidates: {_short_error(body)}")
    parts = (((candidates[0] or {}).get("content") or {}).get("parts")) or []
    for part in parts:
        inline = part.get("inlineData") or part.get("inline_data") or {}
        data = inline.get("data")
        if data:
            return base64.b64decode(data)
    finish = (candidates[0] or {}).get("finishReason") or (candidates[0] or {}).get("finish_reason")
    raise GeminiError(f"Gemini response had no image data. finishReason={finish}")


def _short_error(body: dict) -> str:
    error = body.get("error") or {}
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    return "empty response"
