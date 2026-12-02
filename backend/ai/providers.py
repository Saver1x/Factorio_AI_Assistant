"""Провайдеры ИИ на httpx: Ollama (локально), Anthropic, Google Gemini, OpenAI.

Все принимают готовый `httpx.Client` (в тестах — с MockTransport). Ключи API хранятся только в памяти
объекта: их нет в repr, в сообщениях об ошибках и в URL (Gemini получает ключ в заголовке x-goog-api-key).
Модели по умолчанию — разумные значения, заменяемые аргументом `model` или переменными окружения
(`providers_from_env`); с живыми API они здесь не сверялись.
"""

from __future__ import annotations

import json
import os
from typing import Any, Mapping, Sequence

import httpx

from backend.ai.base import (
    AIProvider,
    ProviderAuthError,
    ProviderResponseError,
    ProviderUnavailable,
)
from backend.ai.models import AIResponse, Message, ToolCall, ToolDefinition, Usage

OLLAMA_URL = "http://127.0.0.1:11434"
ANTHROPIC_URL = "https://api.anthropic.com"
GEMINI_URL = "https://generativelanguage.googleapis.com"
OPENAI_URL = "https://api.openai.com"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_TIMEOUT = 60.0


class _HttpProvider(AIProvider):
    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    def __repr__(self) -> str:  # без ключа
        return f"{type(self).__name__}(model={self.model!r})"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _require_key(self) -> str:
        if not self._api_key:
            raise ProviderAuthError(f"{self.name}: не задан ключ API")
        return self._api_key

    def _request(self, method: str, url: str, *, payload: dict | None = None, headers: dict | None = None) -> dict:
        try:
            response = self._client.request(method, url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"{self.name}: таймаут") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{self.name}: нет связи ({type(exc).__name__})") from exc

        status = response.status_code
        if status in (401, 403):
            raise ProviderAuthError(f"{self.name}: отказ в доступе (HTTP {status})")
        if status == 429 or status >= 500:
            raise ProviderUnavailable(f"{self.name}: HTTP {status}")
        if status >= 400:
            raise ProviderResponseError(f"{self.name}: HTTP {status}: {response.text[:200]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderResponseError(f"{self.name}: ответ не JSON") from exc
        if not isinstance(data, dict):
            raise ProviderResponseError(f"{self.name}: неожиданный формат ответа")
        return data

    def _response(self, text: str, calls: list[ToolCall], finish: str | None, in_tok: Any, out_tok: Any) -> AIResponse:
        return AIResponse(
            text=text,
            tool_calls=calls,
            provider=self.name,
            model=self.model,
            usage=Usage(input_tokens=int(in_tok or 0), output_tokens=int(out_tok or 0)),
            finish_reason=finish,
        )


def _tool_content(value: str) -> Any:
    """Результат инструмента как JSON-объект, если это он, иначе None."""
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


# --- Ollama ----------------------------------------------------------------------------------------


class OllamaProvider(_HttpProvider):
    """Локальная модель через Ollama (/api/chat). `keep_alive` — сколько держать модель в VRAM после ответа."""

    name = "ollama"
    is_local = True

    def __init__(
        self,
        model: str,
        *,
        base_url: str = OLLAMA_URL,
        keep_alive: str | int = "5m",
        required_vram_mb: int | None = None,
        client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(model, base_url=base_url, client=client, timeout=timeout)
        self.keep_alive = keep_alive
        self.required_vram_mb = required_vram_mb

    @staticmethod
    def _message(m: Message) -> dict:
        out: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            out["tool_calls"] = [{"function": {"name": c.name, "arguments": c.arguments}} for c in m.tool_calls]
        if m.role == "tool" and m.name:
            out["tool_name"] = m.name
        return out

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition] | None = None,
        *,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> AIResponse:
        options: dict[str, Any] = {"num_predict": max_tokens}
        if temperature is not None:
            options["temperature"] = temperature
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._message(m) for m in messages],
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": options,
        }
        if tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]
        data = self._request("POST", f"{self.base_url}/api/chat", payload=payload)
        message = data.get("message")
        if not isinstance(message, dict):
            raise ProviderResponseError("ollama: в ответе нет message")
        calls = []
        for i, raw in enumerate(message.get("tool_calls") or []):
            function = (raw or {}).get("function") or {}
            args = function.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError as exc:
                    raise ProviderResponseError("ollama: некорректные аргументы инструмента") from exc
            if not function.get("name") or not isinstance(args, dict):
                raise ProviderResponseError("ollama: некорректный вызов инструмента")
            calls.append(ToolCall(id=f"call_{i}", name=function["name"], arguments=args))
        return self._response(
            message.get("content") or "",
            calls,
            data.get("done_reason"),
            data.get("prompt_eval_count"),
            data.get("eval_count"),
        )

    def is_loaded(self) -> bool:
        """Есть ли эта модель в /api/ps (то есть уже занимает VRAM). Любая ошибка → False."""
        try:
            data = self._request("GET", f"{self.base_url}/api/ps")
        except Exception:
            return False
        wanted = self.model
        base = wanted.split(":")[0]
        for entry in data.get("models") or []:
            loaded = (entry or {}).get("name") or (entry or {}).get("model") or ""
            if loaded == wanted or (":" not in wanted and loaded.split(":")[0] == base):
                return True
        return False

    def unload(self) -> None:
        """Выгрузка модели из VRAM: пустой запрос с keep_alive=0."""
        self._request(
            "POST",
            f"{self.base_url}/api/chat",
            payload={"model": self.model, "messages": [], "keep_alive": 0},
        )


# --- Anthropic ----------------------------------------------------------------------------------------


class AnthropicProvider(_HttpProvider):
    name = "anthropic"

    def __init__(
        self,
        api_key: str | None,
        model: str = "claude-sonnet-5-5",
        *,
        base_url: str = ANTHROPIC_URL,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        super().__init__(model, base_url=base_url, api_key=api_key, client=client, timeout=timeout)

    @staticmethod
    def _convert(messages: Sequence[Message]) -> tuple[str, list[dict]]:
        system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
        out: list[dict] = []
        for m in messages:
            if m.role == "system":
                continue
            if m.role == "user":
                out.append({"role": "user", "content": [{"type": "text", "text": m.content}]})
            elif m.role == "assistant":
                blocks: list[dict] = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in m.tool_calls]
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
            else:  # tool: все результаты одного хода должны лежать в одном user-сообщении
                block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
                previous = out[-1] if out else None
                if previous and previous["role"] == "user" and all(b["type"] == "tool_result" for b in previous["content"]):
                    previous["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return system, out

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition] | None = None,
        *,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> AIResponse:
        key = self._require_key()
        system, converted = self._convert(messages)
        payload: dict[str, Any] = {"model": self.model, "max_tokens": max_tokens, "messages": converted}
        if system:
            payload["system"] = system
        if temperature is not None:
            payload["temperature"] = temperature
        if tools:
            payload["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools
            ]
        headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
        data = self._request("POST", f"{self.base_url}/v1/messages", payload=payload, headers=headers)
        content = data.get("content")
        if not isinstance(content, list):
            raise ProviderResponseError("anthropic: в ответе нет content")
        text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
        calls = [
            ToolCall(id=b["id"], name=b["name"], arguments=b.get("input") or {})
            for b in content
            if b.get("type") == "tool_use"
        ]
        usage = data.get("usage") or {}
        return self._response(text, calls, data.get("stop_reason"), usage.get("input_tokens"), usage.get("output_tokens"))


# --- Google Gemini ------------------------------------------------------------------------------------


class GeminiProvider(_HttpProvider):
    name = "gemini"

    def __init__(
        self,
        api_key: str | None,
        model: str = "gemini-2.5-flash",
        *,
        base_url: str = GEMINI_URL,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        super().__init__(model, base_url=base_url, api_key=api_key, client=client, timeout=timeout)

    @staticmethod
    def _convert(messages: Sequence[Message]) -> tuple[str, list[dict]]:
        system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
        out: list[dict] = []
        for m in messages:
            if m.role == "system":
                continue
            if m.role == "user":
                out.append({"role": "user", "parts": [{"text": m.content}]})
            elif m.role == "assistant":
                parts: list[dict] = []
                if m.content:
                    parts.append({"text": m.content})
                parts += [{"functionCall": {"name": c.name, "args": c.arguments}} for c in m.tool_calls]
                if parts:
                    out.append({"role": "model", "parts": parts})
            else:
                result = _tool_content(m.content)
                part = {"functionResponse": {"name": m.name or "tool", "response": result if result is not None else {"result": m.content}}}
                previous = out[-1] if out else None
                if previous and previous["role"] == "user" and all("functionResponse" in p for p in previous["parts"]):
                    previous["parts"].append(part)
                else:
                    out.append({"role": "user", "parts": [part]})
        return system, out

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition] | None = None,
        *,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> AIResponse:
        key = self._require_key()
        system, contents = self._convert(messages)
        config: dict[str, Any] = {"maxOutputTokens": max_tokens}
        if temperature is not None:
            config["temperature"] = temperature
        payload: dict[str, Any] = {"contents": contents, "generationConfig": config}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            payload["tools"] = [
                {"functionDeclarations": [{"name": t.name, "description": t.description, "parameters": t.parameters} for t in tools]}
            ]
        url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
        data = self._request("POST", url, payload=payload, headers={"x-goog-api-key": key})
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            block = (data.get("promptFeedback") or {}).get("blockReason")
            raise ProviderResponseError(f"gemini: пустой ответ" + (f" (blockReason={block})" if block else ""))
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if "text" in p)
        calls = [
            ToolCall(id=f"call_{i}", name=p["functionCall"]["name"], arguments=p["functionCall"].get("args") or {})
            for i, p in enumerate(p for p in parts if "functionCall" in p)
        ]
        usage = data.get("usageMetadata") or {}
        return self._response(
            text, calls, candidate.get("finishReason"), usage.get("promptTokenCount"), usage.get("candidatesTokenCount")
        )


# --- OpenAI ---------------------------------------------------------------------------------------------


class OpenAIProvider(_HttpProvider):
    name = "openai"

    def __init__(
        self,
        api_key: str | None,
        model: str = "gpt-4o-mini",
        *,
        base_url: str = OPENAI_URL,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        super().__init__(model, base_url=base_url, api_key=api_key, client=client, timeout=timeout)

    @staticmethod
    def _message(m: Message) -> dict:
        if m.role == "assistant" and m.tool_calls:
            return {
                "role": "assistant",
                "content": m.content or None,
                "tool_calls": [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                    for c in m.tool_calls
                ],
            }
        if m.role == "tool":
            return {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content}
        return {"role": m.role, "content": m.content}

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition] | None = None,
        *,
        max_tokens: int = 1024,
        temperature: float | None = None,
    ) -> AIResponse:
        key = self._require_key()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._message(m) for m in messages],
            "max_completion_tokens": max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if tools:
            payload["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]
        data = self._request(
            "POST", f"{self.base_url}/v1/chat/completions", payload=payload, headers={"Authorization": f"Bearer {key}"}
        )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderResponseError("openai: в ответе нет choices")
        choice = choices[0]
        message = choice.get("message") or {}
        calls = []
        for raw in message.get("tool_calls") or []:
            function = raw.get("function") or {}
            try:
                args = json.loads(function.get("arguments") or "{}")
            except ValueError as exc:
                raise ProviderResponseError("openai: некорректные аргументы инструмента") from exc
            if not isinstance(args, dict) or not function.get("name"):
                raise ProviderResponseError("openai: некорректный вызов инструмента")
            calls.append(ToolCall(id=raw.get("id") or f"call_{len(calls)}", name=function["name"], arguments=args))
        usage = data.get("usage") or {}
        return self._response(
            message.get("content") or "", calls, choice.get("finish_reason"), usage.get("prompt_tokens"), usage.get("completion_tokens")
        )


# --- сборка из окружения -----------------------------------------------------------------------------


def providers_from_env(
    env: Mapping[str, str] | None = None,
    *,
    client: httpx.Client | None = None,
) -> tuple[OllamaProvider | None, list[AIProvider]]:
    """(локальный Ollama или None, облачные провайдеры по порядку Anthropic → Gemini → OpenAI).

    Облачный провайдер создаётся только при наличии ключа: ANTHROPIC_API_KEY, GEMINI_API_KEY
    (или GOOGLE_API_KEY), OPENAI_API_KEY. Модели: OLLAMA_MODEL, ANTHROPIC_MODEL, GEMINI_MODEL, OPENAI_MODEL.
    """
    env = os.environ if env is None else env
    local = None
    if env.get("OLLAMA_MODEL"):
        vram = env.get("OLLAMA_VRAM_MB")
        local = OllamaProvider(
            env["OLLAMA_MODEL"],
            base_url=env.get("OLLAMA_URL", OLLAMA_URL),
            required_vram_mb=int(vram) if vram and vram.isdigit() else None,
            client=client,
        )
    cloud: list[AIProvider] = []
    if env.get("ANTHROPIC_API_KEY"):
        cloud.append(AnthropicProvider(env["ANTHROPIC_API_KEY"], env.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), client=client))
    gemini_key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
    if gemini_key:
        cloud.append(GeminiProvider(gemini_key, env.get("GEMINI_MODEL", "gemini-2.5-flash"), client=client))
    if env.get("OPENAI_API_KEY"):
        cloud.append(OpenAIProvider(env["OPENAI_API_KEY"], env.get("OPENAI_MODEL", "gpt-4o-mini"), client=client))
    return local, cloud
