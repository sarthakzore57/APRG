import json
import re
import time
from abc import ABC, abstractmethod
from http.client import RemoteDisconnected
from socket import gaierror

from google import genai
from google.genai import types
from google.genai.errors import APIError, ServerError
from requests import RequestException

from app.core.config import get_settings


def _repair_json_text(raw: str) -> str:
    """Repair invalid backslash escapes, raw control chars, trailing commas, and truncated closures."""
    out: list[str] = []
    stack: list[str] = []
    in_string = False
    i = 0
    n = len(raw)

    while i < n:
        ch = raw[i]
        if in_string:
            if ch == "\\":
                if i + 1 >= n:
                    out.append("\\\\")
                    i += 1
                    continue
                nxt = raw[i + 1]
                if nxt in '"\\/bfnrt':
                    out.append("\\" + nxt)
                    i += 2
                elif nxt == "u":
                    hex_part = raw[i + 2 : i + 6]
                    if len(hex_part) == 4 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
                        out.append("\\u" + hex_part)
                        i += 6
                    else:
                        out.append("\\\\u")
                        i += 2
                else:
                    out.append("\\\\" + nxt)
                    i += 2
            elif ch == '"':
                in_string = False
                out.append(ch)
                i += 1
            elif ch == "\n":
                out.append("\\n")
                i += 1
            elif ch == "\r":
                out.append("\\r")
                i += 1
            elif ch == "\t":
                out.append("\\t")
                i += 1
            elif ord(ch) < 0x20:
                out.append(" ")
                i += 1
            else:
                out.append(ch)
                i += 1
        else:
            if ch == '"':
                in_string = True
                out.append(ch)
            elif ch == "{":
                stack.append("}")
                out.append(ch)
            elif ch == "[":
                stack.append("]")
                out.append(ch)
            elif ch in "}]":
                # Drop trailing comma immediately preceding a closing brace/bracket.
                j = len(out) - 1
                while j >= 0 and out[j] in " \t\r\n":
                    j -= 1
                if j >= 0 and out[j] == ",":
                    out.pop(j)
                if stack and stack[-1] == ch:
                    stack.pop()
                out.append(ch)
            else:
                out.append(ch)
            i += 1

    if in_string:
        out.append('"')
    while stack:
        j = len(out) - 1
        while j >= 0 and out[j] in " \t\r\n":
            j -= 1
        if j >= 0 and out[j] == ",":
            out.pop(j)
        out.append(stack.pop())

    return "".join(out)


def parse_ai_json(text: str) -> dict:
    """Extract and parse a JSON object from LLM output, repairing common escape/truncation issues."""
    cleaned = text.strip()
    if "```json" in cleaned:
        cleaned = cleaned.split("```json", 1)[1]
        if "```" in cleaned:
            cleaned = cleaned.split("```", 1)[0]
    elif "```" in cleaned:
        cleaned = cleaned.split("```", 1)[1]
        if "```" in cleaned:
            cleaned = cleaned.split("```", 1)[0]

    cleaned = cleaned.strip()
    if "{" not in cleaned:
        raise ValueError("Expected JSON object from AI response")

    candidate = cleaned[cleaned.index("{") :]
    variants = [candidate]
    last_brace = candidate.rfind("}")
    if last_brace != -1 and last_brace < len(candidate) - 1:
        variants.append(candidate[: last_brace + 1])

    for variant in variants:
        try:
            parsed = json.loads(variant, strict=False)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    last_err: Exception | None = None
    for variant in variants:
        try:
            repaired = _repair_json_text(variant)
            parsed = json.loads(repaired, strict=False)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError) as exc:
            last_err = exc

    raise last_err or ValueError("Expected JSON object from AI response")


class AIProvider(ABC):
    @abstractmethod
    def generate_json(self, prompt: str) -> dict:
        raise NotImplementedError

    @abstractmethod
    def generate_text(self, prompt: str) -> str:
        raise NotImplementedError

    @abstractmethod
    def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    @abstractmethod
    def describe_image(self, image_bytes: bytes, mime_type: str = "image/png", prompt: str = "") -> str:
        raise NotImplementedError


class GeminiProvider(AIProvider):
    def __init__(self) -> None:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is required for AI generation and embeddings")
        self.settings = settings
        self.client = genai.Client(api_key=settings.gemini_api_key)

    def generate_text(self, prompt: str, response_mime_type: str | None = None) -> str:
        last_error: Exception | None = None
        config = types.GenerateContentConfig(response_mime_type=response_mime_type) if response_mime_type else None
        for model in self.settings.generation_models:
            for attempt in range(self.settings.gemini_max_retries + 1):
                try:
                    kwargs = {"model": model, "contents": prompt}
                    if config is not None:
                        kwargs["config"] = config
                    response = self.client.models.generate_content(**kwargs)
                    return response.text or ""
                except (APIError, ServerError, RequestException, OSError, RemoteDisconnected, gaierror) as exc:
                    last_error = exc
                    if isinstance(exc, APIError) and getattr(exc, "code", None) == 400 and config is not None:
                        # Some models or endpoints reject response_mime_type; retry without structured config.
                        config = None
                        continue
                    if isinstance(exc, (APIError, ServerError)) and not self._should_retry(exc):
                        break
                    if attempt == self.settings.gemini_max_retries:
                        break
                    time.sleep(self.settings.gemini_retry_delay_seconds * (attempt + 1))
        detail = str(last_error) if last_error else "unknown error"
        models = ", ".join(self.settings.generation_models)
        raise RuntimeError(f"Gemini generation failed after trying {models}: {detail}") from last_error

    def generate_json(self, prompt: str) -> dict:
        json_prompt = (
            prompt
            + "\nReturn strict valid JSON only. Properly escape all backslashes (\\\\) and quotes (\\\") inside strings. "
            + "Do not wrap the JSON in markdown fences or add commentary."
        )
        last_exc: Exception | None = None
        for attempt in range(2):
            raw = self.generate_text(
                json_prompt if attempt == 0 else json_prompt + "\nCRITICAL: Ensure every JSON string is validly escaped.",
                response_mime_type="application/json",
            )
            try:
                return parse_ai_json(raw)
            except (json.JSONDecodeError, ValueError) as exc:
                last_exc = exc
        raise last_exc or ValueError("Failed to parse JSON from AI response")

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            result = self._embed_with_retry(text)
            vectors.append(result.embeddings[0].values)
        return vectors

    def describe_image(self, image_bytes: bytes, mime_type: str = "image/png", prompt: str = "") -> str:
        from google.genai import types

        instruction = prompt or (
            "Analyze this uploaded project attachment image (which may be a technical diagram, "
            "CAD / architectural drawing, site photograph, laboratory test graph, structural model, "
            "schematic circuit, calculation sheet, survey chart, or software UI). "
            "1. Identify the academic discipline/domain (e.g. Civil Engineering, Mechanical, Electrical, Computer Science, Management, etc.). "
            "2. Extract ALL readable text, axis metrics, table values, equations, labels, and component names. "
            "3. Detail the technical workflow, structural elements, process steps, or physical setup shown. "
            "4. Summarize the key empirical findings, test results, or design parameters so they can be cited in a formal academic project report."
        )
        try:
            part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
        except Exception:
            return "Image exhibit provided as project empirical documentation."

        last_error: Exception | None = None
        for model in self.settings.generation_models:
            for attempt in range(self.settings.gemini_max_retries + 1):
                try:
                    response = self.client.models.generate_content(
                        model=model,
                        contents=[instruction, part],
                    )
                    return response.text or ""
                except (APIError, ServerError) as exc:
                    last_error = exc
                    if not self._should_retry(exc) or attempt == self.settings.gemini_max_retries:
                        break
                    time.sleep(self.settings.gemini_retry_delay_seconds * (attempt + 1))
                except Exception as exc:
                    last_error = exc
                    break
        return "Image exhibit provided as project empirical documentation."

    def _embed_with_retry(self, text: str):
        last_error: Exception | None = None
        for attempt in range(self.settings.gemini_max_retries + 1):
            try:
                return self.client.models.embed_content(
                    model=self.settings.gemini_embedding_model,
                    contents=text[:8000],
                )
            except (APIError, ServerError, RequestException, OSError, RemoteDisconnected, gaierror) as exc:
                last_error = exc
                if isinstance(exc, (APIError, ServerError)) and not self._should_retry(exc):
                    break
                if attempt == self.settings.gemini_max_retries:
                    break
                time.sleep(self.settings.gemini_retry_delay_seconds * (attempt + 1))
        detail = str(last_error) if last_error else "unknown error"
        raise RuntimeError(
            "Gemini embedding failed. Check internet/DNS access to generativelanguage.googleapis.com "
            f"and verify GEMINI_API_KEY. Detail: {detail}"
        ) from last_error

    def _should_retry(self, exc: Exception) -> bool:
        code = getattr(exc, "code", None)
        status = str(getattr(exc, "status", "") or "").upper()
        message = str(exc).lower()
        return code in {429, 500, 502, 503, 504} or status in {"RESOURCE_EXHAUSTED", "UNAVAILABLE", "INTERNAL"} or "high demand" in message


def get_ai_provider() -> AIProvider:
    return GeminiProvider()
