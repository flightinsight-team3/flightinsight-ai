"""Chat models the agent can run on: Gemini (cloud) or a local Ollama model.

Settings (.env): GOOGLE_API_KEY, GEMINI_MODEL, GEMINI_FALLBACK_MODELS (comma-separated),
GEMINI_THINKING (off, low, medium, high or default), OLLAMA_BASE_URL, OLLAMA_CHAT_MODEL.
Embeddings always stay on Ollama + nomic-embed-text, whichever chat model is used.
"""

from __future__ import annotations

from app.settings import load_dotenv, setting
from etl.embeddings import DEFAULT_BASE_URL

PROVIDERS = ("gemini", "ollama")
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"  # 3.6-flash often returned 503 (high demand)
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
# Tried in order when the Gemini model fails, e.g. 503 "model is experiencing high demand" or
# 429 rate limits. Each model has its own quota, so a third model helps when two are limited
# at once; gemini-3.5-flash answered our checks correctly but more slowly, so it comes last.
DEFAULT_GEMINI_FALLBACKS = "gemini-3.1-flash-lite,gemini-3.5-flash"
GEMINI_TIMEOUT = 20  # seconds; with low thinking a call takes ~3-5 s, so a hang means overload
# Gemini 3 "thinks" before answering, which was ~16 s of each ~18 s call in our tests; "low"
# took ~3 s and "off" ~1.4 s. The agent calls the model 2-4 times per question.
DEFAULT_GEMINI_THINKING = "low"
THINKING_LEVELS = ("off", "low", "medium", "high", "default")
OLLAMA_NUM_CTX = 16384  # tool results (report narratives) are long; Ollama's default is 4096


def default_model(provider: str) -> str:
    load_dotenv()
    if provider == "gemini":
        return setting("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    if provider == "ollama":
        return setting("OLLAMA_CHAT_MODEL", DEFAULT_OLLAMA_MODEL)
    raise ValueError(f"Unknown provider {provider!r}; choose one of {PROVIDERS}")


def make_llm(provider: str, model: str | None = None):
    """A LangChain chat model that supports tool calling."""
    model = model or default_model(provider)
    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        # Temperature is left at Gemini's default: Google advises against lowering it for
        # Gemini 3+ models (it can cause looping).
        return ChatGoogleGenerativeAI(
            model=model,
            google_api_key=setting("GOOGLE_API_KEY"),
            max_retries=0,
            timeout=GEMINI_TIMEOUT,
            **thinking_options(setting("GEMINI_THINKING", DEFAULT_GEMINI_THINKING)),
        )
    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=model,
        base_url=setting("OLLAMA_BASE_URL", DEFAULT_BASE_URL),
        temperature=0,
        num_ctx=OLLAMA_NUM_CTX,
        keep_alive="30m",
    )


def thinking_options(level: str) -> dict:
    """Keyword arguments for ChatGoogleGenerativeAI that set how long Gemini thinks."""
    level = level.strip().lower()
    if level not in THINKING_LEVELS:
        raise ValueError(f"GEMINI_THINKING must be one of {THINKING_LEVELS}, got {level!r}")
    if level == "default":
        return {}
    if level == "off":
        return {"thinking_budget": 0}
    return {"thinking_config": {"thinking_level": level}}


def fallback_llms(provider: str, model: str | None = None) -> list:
    """Models to try when the main one fails. Gemini only; a local Ollama model has no
    capacity errors to fall back from."""
    if provider != "gemini":
        return []
    model = model or default_model(provider)
    names = setting("GEMINI_FALLBACK_MODELS", DEFAULT_GEMINI_FALLBACKS)
    return [make_llm("gemini", n.strip()) for n in names.split(",") if n.strip() not in ("", model)]
