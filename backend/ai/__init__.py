"""Гибридный ИИ-роутер: локальная модель на GPU (Ollama) + облачные API (Claude, Gemini, ChatGPT)."""

from backend.ai.base import (
    AIError,
    AIProvider,
    AllProvidersFailed,
    NoProviderAvailable,
    ProviderAuthError,
    ProviderResponseError,
    ProviderUnavailable,
)
from backend.ai.models import (
    AIResponse,
    Message,
    RoutingMode,
    ToolCall,
    ToolDefinition,
    Usage,
)
from backend.ai.providers import (
    AnthropicProvider,
    GeminiProvider,
    OllamaProvider,
    OpenAIProvider,
    providers_from_env,
)
from backend.ai.router import AIRouter, RouteTrace, ToolRun
from backend.ai.tools import SYSTEM_PROMPT, ToolRegistry, build_world_tools

__all__ = [
    "AIError",
    "AIProvider",
    "AIResponse",
    "AIRouter",
    "AllProvidersFailed",
    "AnthropicProvider",
    "GeminiProvider",
    "Message",
    "NoProviderAvailable",
    "OllamaProvider",
    "OpenAIProvider",
    "ProviderAuthError",
    "ProviderResponseError",
    "ProviderUnavailable",
    "RouteTrace",
    "RoutingMode",
    "SYSTEM_PROMPT",
    "ToolCall",
    "ToolDefinition",
    "ToolRegistry",
    "ToolRun",
    "Usage",
    "build_world_tools",
    "providers_from_env",
]
