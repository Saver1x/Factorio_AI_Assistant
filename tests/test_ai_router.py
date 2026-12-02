import json
from typing import Callable

import httpx
import pytest

from backend.ai import (
    AIRouter,
    AllProvidersFailed,
    AnthropicProvider,
    GeminiProvider,
    Message,
    NoProviderAvailable,
    OllamaProvider,
    OpenAIProvider,
    ProviderAuthError,
    ProviderResponseError,
    ProviderUnavailable,
    RoutingMode,
    ToolCall,
    ToolDefinition,
    providers_from_env,
)
from backend.ai.base import AIProvider
from backend.ai.models import AIResponse
from backend.hardware import VramMonitor

KEY = "fake-test-key-not-real"
TOOL = ToolDefinition(
    name="get_world_summary",
    description="Сводка",
    parameters={"type": "object", "properties": {"limit": {"type": "integer"}}},
)
CALL = ToolCall(id="call_a", name="get_world_summary", arguments={"limit": 3})
CONVERSATION = [
    Message.system("Ты ассистент"),
    Message.user("Что с заводом?"),
    Message.assistant("Смотрю", [CALL]),
    Message.tool_result(CALL, json.dumps({"entities": 5})),
]


def client_for(handler: Callable[[httpx.Request], httpx.Response], seen: list | None = None) -> httpx.Client:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(wrapped))


def body(request: httpx.Request) -> dict:
    return json.loads(request.content)


def ok(data: dict) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(200, json=data)


# --- Ollama -------------------------------------------------------------------------------------


def test_ollama_request_and_tool_calls():
    seen: list[httpx.Request] = []
    reply = {
        "message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "get_world_summary", "arguments": {"limit": 3}}}]},
        "done_reason": "stop",
        "prompt_eval_count": 12,
        "eval_count": 7,
    }
    provider = OllamaProvider("qwen2.5:7b", keep_alive="10m", client=client_for(ok(reply), seen))

    response = provider.complete(CONVERSATION, [TOOL], max_tokens=200, temperature=0.2)

    request = seen[0]
    assert str(request.url) == "http://127.0.0.1:11434/api/chat"
    payload = body(request)
    assert payload["model"] == "qwen2.5:7b" and payload["stream"] is False and payload["keep_alive"] == "10m"
    assert payload["options"] == {"num_predict": 200, "temperature": 0.2}
    assert payload["tools"][0]["function"]["name"] == "get_world_summary"
    assert payload["messages"][2]["tool_calls"][0]["function"]["arguments"] == {"limit": 3}
    assert payload["messages"][3] == {"role": "tool", "content": '{"entities": 5}', "tool_name": "get_world_summary"}
    assert response.tool_calls == [ToolCall(id="call_0", name="get_world_summary", arguments={"limit": 3})]
    assert response.provider == "ollama" and response.usage.input_tokens == 12 and response.usage.output_tokens == 7
    assert response.wants_tools


def test_ollama_plain_text_and_no_tools_field():
    seen: list[httpx.Request] = []
    provider = OllamaProvider("m", client=client_for(ok({"message": {"content": "Привіт"}}), seen))

    response = provider.complete([Message.user("hi")])

    assert response.text == "Привіт" and not response.wants_tools
    assert "tools" not in body(seen[0])


def test_ollama_unload_sends_keep_alive_zero():
    seen: list[httpx.Request] = []
    provider = OllamaProvider("qwen2.5:7b", client=client_for(ok({"done": True}), seen))

    provider.unload()

    assert body(seen[0]) == {"model": "qwen2.5:7b", "messages": [], "keep_alive": 0}


@pytest.mark.parametrize(
    "model, listed, expected",
    [
        ("qwen2.5:7b", ["qwen2.5:7b"], True),
        ("qwen2.5", ["qwen2.5:latest"], True),
        ("qwen2.5:7b", ["qwen2.5:14b"], False),
        ("qwen2.5:7b", [], False),
    ],
)
def test_ollama_is_loaded_checks_api_ps(model, listed, expected):
    data = {"models": [{"name": n} for n in listed]}
    provider = OllamaProvider(model, client=client_for(ok(data)))

    assert provider.is_loaded() is expected


def test_ollama_is_loaded_is_false_when_server_is_down():
    def down(request):
        raise httpx.ConnectError("refused")

    assert OllamaProvider("m", client=client_for(down)).is_loaded() is False


def test_ollama_errors_map_to_provider_errors():
    def status(code):
        return OllamaProvider("m", client=client_for(lambda r: httpx.Response(code, text="boom")))

    with pytest.raises(ProviderUnavailable):
        status(503).complete([Message.user("x")])
    with pytest.raises(ProviderResponseError, match="404"):
        status(404).complete([Message.user("x")])
    with pytest.raises(ProviderResponseError):
        OllamaProvider("m", client=client_for(ok({"no": "message"}))).complete([Message.user("x")])

    def timeout(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ProviderUnavailable, match="таймаут"):
        OllamaProvider("m", client=client_for(timeout)).complete([Message.user("x")])


# --- Anthropic ----------------------------------------------------------------------------------


def test_anthropic_request_format_and_tool_use_response():
    seen: list[httpx.Request] = []
    reply = {
        "content": [
            {"type": "text", "text": "Проверяю."},
            {"type": "tool_use", "id": "toolu_1", "name": "get_world_summary", "input": {"limit": 1}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 30, "output_tokens": 9},
    }
    provider = AnthropicProvider(KEY, "claude-sonnet-5-5", client=client_for(ok(reply), seen))

    response = provider.complete(CONVERSATION, [TOOL], max_tokens=300)

    request = seen[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == KEY and request.headers["anthropic-version"] == "2023-06-01"
    payload = body(request)
    assert payload["system"] == "Ты ассистент" and payload["max_tokens"] == 300 and "temperature" not in payload
    assert payload["tools"][0]["input_schema"] == TOOL.parameters
    assert [m["role"] for m in payload["messages"]] == ["user", "assistant", "user"]
    assert payload["messages"][1]["content"][1] == {"type": "tool_use", "id": "call_a", "name": "get_world_summary", "input": {"limit": 3}}
    assert payload["messages"][2]["content"] == [{"type": "tool_result", "tool_use_id": "call_a", "content": '{"entities": 5}'}]
    assert response.text == "Проверяю." and response.tool_calls[0].id == "toolu_1"
    assert response.finish_reason == "tool_use" and response.usage.output_tokens == 9


def test_anthropic_merges_parallel_tool_results_into_one_user_message():
    seen: list[httpx.Request] = []
    calls = [ToolCall(id="a", name="t1"), ToolCall(id="b", name="t2")]
    messages = [Message.user("x"), Message.assistant("", calls)] + [Message.tool_result(c, "{}") for c in calls]
    provider = AnthropicProvider(KEY, client=client_for(ok({"content": [{"type": "text", "text": "ok"}]}), seen))

    provider.complete(messages)

    converted = body(seen[0])["messages"]
    assert [m["role"] for m in converted] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in converted[2]["content"]] == ["a", "b"]


def test_anthropic_errors_and_key_never_leaks():
    def provider(code, text="bad"):
        return AnthropicProvider(KEY, client=client_for(lambda r: httpx.Response(code, text=text)))

    with pytest.raises(ProviderAuthError) as auth:
        provider(401).complete([Message.user("x")])
    with pytest.raises(ProviderUnavailable):
        provider(429).complete([Message.user("x")])
    with pytest.raises(ProviderUnavailable):
        provider(529).complete([Message.user("x")])
    with pytest.raises(ProviderResponseError):
        provider(400).complete([Message.user("x")])

    assert KEY not in str(auth.value) and KEY not in repr(provider(200))


def test_missing_api_key_is_an_auth_error_without_network_call():
    seen: list[httpx.Request] = []
    provider = AnthropicProvider(None, client=client_for(ok({}), seen))

    with pytest.raises(ProviderAuthError, match="ключ"):
        provider.complete([Message.user("x")])
    assert seen == []


# --- Gemini -------------------------------------------------------------------------------------


def test_gemini_request_format_and_function_call_response():
    seen: list[httpx.Request] = []
    reply = {
        "candidates": [
            {
                "content": {"parts": [{"text": "Секунду"}, {"functionCall": {"name": "get_world_summary", "args": {"limit": 2}}}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 5},
    }
    provider = GeminiProvider(KEY, "gemini-2.5-flash", client=client_for(ok(reply), seen))

    response = provider.complete(CONVERSATION, [TOOL], max_tokens=128, temperature=0.0)

    request = seen[0]
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    assert request.headers["x-goog-api-key"] == KEY and KEY not in str(request.url)
    payload = body(request)
    assert payload["systemInstruction"] == {"parts": [{"text": "Ты ассистент"}]}
    assert payload["generationConfig"] == {"maxOutputTokens": 128, "temperature": 0.0}
    assert payload["tools"][0]["functionDeclarations"][0]["name"] == "get_world_summary"
    assert [c["role"] for c in payload["contents"]] == ["user", "model", "user"]
    assert payload["contents"][1]["parts"][1]["functionCall"] == {"name": "get_world_summary", "args": {"limit": 3}}
    assert payload["contents"][2]["parts"][0]["functionResponse"] == {"name": "get_world_summary", "response": {"entities": 5}}
    assert response.text == "Секунду" and response.tool_calls[0].arguments == {"limit": 2}
    assert response.usage.input_tokens == 20 and response.finish_reason == "STOP"


def test_gemini_wraps_non_object_tool_result():
    seen: list[httpx.Request] = []
    messages = [Message.user("x"), Message.assistant("", [CALL]), Message.tool_result(CALL, "просто текст")]
    provider = GeminiProvider(KEY, client=client_for(ok({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}), seen))

    provider.complete(messages)

    assert body(seen[0])["contents"][2]["parts"][0]["functionResponse"]["response"] == {"result": "просто текст"}


def test_gemini_blocked_prompt_is_a_response_error():
    provider = GeminiProvider(KEY, client=client_for(ok({"promptFeedback": {"blockReason": "SAFETY"}})))

    with pytest.raises(ProviderResponseError, match="SAFETY"):
        provider.complete([Message.user("x")])


# --- OpenAI -------------------------------------------------------------------------------------


def test_openai_request_format_and_tool_calls_response():
    seen: list[httpx.Request] = []
    reply = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [{"id": "call_9", "type": "function", "function": {"name": "get_world_summary", "arguments": '{"limit": 4}'}}],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 40, "completion_tokens": 11},
    }
    provider = OpenAIProvider(KEY, "gpt-4o-mini", client=client_for(ok(reply), seen))

    response = provider.complete(CONVERSATION, [TOOL], max_tokens=64)

    request = seen[0]
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    payload = body(request)
    assert payload["max_completion_tokens"] == 64 and "temperature" not in payload
    assert payload["messages"][0] == {"role": "system", "content": "Ты ассистент"}
    assert payload["messages"][2]["tool_calls"][0]["function"]["arguments"] == '{"limit": 3}'
    assert payload["messages"][3] == {"role": "tool", "tool_call_id": "call_a", "content": '{"entities": 5}'}
    assert payload["tools"][0]["type"] == "function"
    assert response.text == "" and response.tool_calls == [ToolCall(id="call_9", name="get_world_summary", arguments={"limit": 4})]
    assert response.usage.output_tokens == 11


def test_openai_bad_tool_arguments_are_a_response_error():
    reply = {"choices": [{"message": {"tool_calls": [{"id": "c", "function": {"name": "t", "arguments": "{oops"}}]}}]}
    provider = OpenAIProvider(KEY, client=client_for(ok(reply)))

    with pytest.raises(ProviderResponseError, match="аргументы"):
        provider.complete([Message.user("x")])


def test_non_json_and_non_object_bodies_are_response_errors():
    for response in (httpx.Response(200, text="<html>"), httpx.Response(200, json=[1, 2])):
        provider = OpenAIProvider(KEY, client=client_for(lambda r, resp=response: resp))
        with pytest.raises(ProviderResponseError):
            provider.complete([Message.user("x")])


# --- providers_from_env -------------------------------------------------------------------------


def test_providers_from_env_builds_only_configured_providers():
    local, cloud = providers_from_env(
        {"OLLAMA_MODEL": "qwen2.5:7b", "OLLAMA_VRAM_MB": "4700", "ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o", "GOOGLE_API_KEY": "g"}
    )

    assert local.model == "qwen2.5:7b" and local.required_vram_mb == 4700
    assert [p.name for p in cloud] == ["anthropic", "gemini", "openai"]
    assert providers_from_env({}) == (None, [])
    assert repr(cloud[0]) == "AnthropicProvider(model='claude-sonnet-5-5')"  # ключа в repr нет


# --- AIRouter -----------------------------------------------------------------------------------


class FakeProvider(AIProvider):
    def __init__(self, name, *, local=False, error: Exception | None = None, loaded=False, required_vram_mb=None, text=None):
        self.name = name
        self.model = f"{name}-model"
        self.is_local = local
        self.error = error
        self.loaded = loaded
        self.required_vram_mb = required_vram_mb
        self.text = text or f"ответ {name}"
        self.calls = 0
        self.unloaded = 0
        self.received: list = []

    def complete(self, messages, tools=None, *, max_tokens=1024, temperature=None):
        self.calls += 1
        self.received.append((list(messages), tools, max_tokens, temperature))
        if self.error:
            raise self.error
        return AIResponse(text=self.text, provider=self.name, model=self.model)

    def is_loaded(self):
        return self.loaded

    def unload(self):
        self.unloaded += 1
        self.loaded = False


def vram(free_mb: int | None) -> VramMonitor:
    def runner(args, timeout):
        if free_mb is None:
            raise FileNotFoundError()
        return f"8188, {8188 - free_mb}, {free_mb}"

    return VramMonitor(runner=runner)


USER = [Message.user("привет")]


def test_hybrid_uses_local_model_when_vram_is_enough():
    local, cloud = FakeProvider("ollama", local=True, required_vram_mb=4500), FakeProvider("anthropic")
    router = AIRouter(local=local, cloud=[cloud], vram=vram(6500))  # 4500 + 1500 = 6000 <= 6500

    response = router.complete(USER, max_tokens=77, temperature=0.5)

    assert response.provider == "ollama" and (local.calls, cloud.calls) == (1, 0)
    assert local.received[0][2:] == (77, 0.5)
    assert router.last_trace.provider == "ollama" and not router.last_trace.used_fallback


def test_hybrid_skips_local_model_when_vram_is_low_without_calling_it():
    local, cloud = FakeProvider("ollama", local=True, required_vram_mb=4500), FakeProvider("anthropic")
    router = AIRouter(local=local, cloud=[cloud], vram=vram(5000))

    response = router.complete(USER)

    assert response.provider == "anthropic" and (local.calls, cloud.calls) == (0, 1)
    assert router.last_trace.used_fallback and "мало VRAM" in router.last_trace.skipped[0][1]


def test_router_override_of_required_vram_beats_provider_value():
    local = FakeProvider("ollama", local=True, required_vram_mb=100)
    router = AIRouter(local=local, cloud=[FakeProvider("anthropic")], vram=vram(5000), local_vram_mb=4500)

    assert router.complete(USER).provider == "anthropic"


def test_hybrid_falls_back_to_cloud_on_local_error():
    local = FakeProvider("ollama", local=True, error=ProviderUnavailable("ollama: нет связи"))
    cloud = FakeProvider("anthropic")
    router = AIRouter(local=local, cloud=[cloud], vram=vram(8000))

    response = router.complete(USER)

    assert response.provider == "anthropic" and local.calls == 1
    assert router.last_trace.errors == [("ollama", "ollama: нет связи")]
    assert router.last_trace.used_fallback


def test_hybrid_falls_back_on_bad_local_response_too():
    local = FakeProvider("ollama", local=True, error=ProviderResponseError("битый ответ"))
    router = AIRouter(local=local, cloud=[FakeProvider("openai")], vram=vram(8000))

    assert router.complete(USER).provider == "openai"


def test_already_loaded_model_is_used_even_when_free_vram_is_below_load_threshold():
    local = FakeProvider("ollama", local=True, required_vram_mb=4500, loaded=True)
    router = AIRouter(local=local, cloud=[FakeProvider("anthropic")], vram=vram(1000))  # 1000 >= critical 600

    assert router.complete(USER).provider == "ollama"
    assert local.unloaded == 0


def test_loaded_model_is_unloaded_when_vram_becomes_critical():
    local = FakeProvider("ollama", local=True, required_vram_mb=4500, loaded=True)
    router = AIRouter(local=local, cloud=[FakeProvider("anthropic")], vram=vram(300))

    response = router.complete(USER)

    assert response.provider == "anthropic" and local.unloaded == 1 and local.calls == 0
    assert "выгружена" in router.last_trace.skipped[0][1]


def test_hybrid_without_gpu_info_goes_to_cloud_unless_unknown_is_ok():
    def build(**kwargs):
        local = FakeProvider("ollama", local=True, required_vram_mb=4500)
        return AIRouter(local=local, cloud=[FakeProvider("anthropic")], vram=vram(None), **kwargs), local

    router, local = build()
    assert router.complete(USER).provider == "anthropic" and local.calls == 0

    router, local = build(unknown_vram_ok=True)
    assert router.complete(USER).provider == "ollama"


def test_without_monitor_local_model_is_always_allowed():
    router = AIRouter(local=FakeProvider("ollama", local=True), cloud=[FakeProvider("anthropic")])

    assert router.complete(USER).provider == "ollama"


def test_hybrid_without_local_uses_cloud():
    router = AIRouter(cloud=[FakeProvider("anthropic")], vram=vram(8000))

    assert router.complete(USER).provider == "anthropic"


def test_local_only_never_touches_cloud():
    local, cloud = FakeProvider("ollama", local=True), FakeProvider("anthropic")
    router = AIRouter(local=local, cloud=[cloud], mode=RoutingMode.LOCAL_ONLY)

    assert router.complete(USER).provider == "ollama" and cloud.calls == 0


def test_local_only_refuses_instead_of_risking_oom():
    local = FakeProvider("ollama", local=True, required_vram_mb=4500)
    router = AIRouter(local=local, cloud=[FakeProvider("anthropic")], mode="local_only", vram=vram(2000))

    with pytest.raises(NoProviderAvailable, match="VRAM"):
        router.complete(USER)
    assert local.calls == 0


def test_local_only_without_local_model_and_local_error():
    with pytest.raises(NoProviderAvailable):
        AIRouter(mode=RoutingMode.LOCAL_ONLY).complete(USER)

    failing = FakeProvider("ollama", local=True, error=ProviderUnavailable("down"))
    with pytest.raises(AllProvidersFailed) as failed:
        AIRouter(local=failing, cloud=[FakeProvider("anthropic")], mode=RoutingMode.LOCAL_ONLY).complete(USER)
    assert failed.value.errors == [("ollama", "down")]


def test_cloud_only_ignores_local_and_fails_over_in_order():
    local = FakeProvider("ollama", local=True)
    broken = FakeProvider("anthropic", error=ProviderUnavailable("429"))
    no_key = FakeProvider("gemini", error=ProviderAuthError("нет ключа"))
    good = FakeProvider("openai")
    router = AIRouter(local=local, cloud=[broken, no_key, good], mode=RoutingMode.CLOUD_ONLY)

    response = router.complete(USER)

    assert response.provider == "openai" and local.calls == 0
    assert [name for name, _ in router.last_trace.errors] == ["anthropic", "gemini"]


def test_cloud_only_without_cloud_providers():
    with pytest.raises(NoProviderAvailable):
        AIRouter(local=FakeProvider("ollama", local=True), mode=RoutingMode.CLOUD_ONLY).complete(USER)


def test_all_providers_failed_lists_every_error():
    router = AIRouter(
        local=FakeProvider("ollama", local=True, error=ProviderUnavailable("a")),
        cloud=[FakeProvider("anthropic", error=ProviderUnavailable("b"))],
    )

    with pytest.raises(AllProvidersFailed) as failed:
        router.complete(USER)

    assert failed.value.errors == [("ollama", "a"), ("anthropic", "b")]
    assert "ollama: a" in str(failed.value)


def test_hybrid_with_nothing_available_raises():
    with pytest.raises(NoProviderAvailable):
        AIRouter(mode=RoutingMode.HYBRID).complete(USER)


def test_non_ai_exceptions_are_not_swallowed():
    local = FakeProvider("ollama", local=True, error=RuntimeError("bug"))

    with pytest.raises(RuntimeError):
        AIRouter(local=local, cloud=[FakeProvider("anthropic")]).complete(USER)


def test_end_to_end_with_real_providers_on_mock_transport():
    """Hybrid: Ollama отвечает 500 → запрос уходит в Anthropic; ключ не попал в запрос к Ollama."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "127.0.0.1" and request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.host == "127.0.0.1":
            return httpx.Response(500, text="model crashed")
        return httpx.Response(200, json={"content": [{"type": "text", "text": "из облака"}], "usage": {"input_tokens": 1, "output_tokens": 2}})

    client = client_for(handler, seen)
    router = AIRouter(
        local=OllamaProvider("qwen2.5:7b", required_vram_mb=4500, client=client),
        cloud=[AnthropicProvider(KEY, client=client)],
        vram=vram(7000),
    )

    response = router.complete([Message.system("s"), Message.user("привет")])

    assert response.text == "из облака" and response.provider == "anthropic"
    assert router.last_trace.errors[0][0] == "ollama" and "500" in router.last_trace.errors[0][1]
    ollama_requests = [r for r in seen if r.url.host == "127.0.0.1"]
    assert ollama_requests and all("x-api-key" not in r.headers for r in ollama_requests)
