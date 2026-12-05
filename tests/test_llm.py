"""Model selection and Gemini fallbacks. No network: make_llm is replaced."""

import pytest

from app.agent import llm


@pytest.fixture
def made(monkeypatch):
    names = []
    monkeypatch.setattr(llm, "make_llm", lambda provider, model=None: names.append(model) or model)
    monkeypatch.setattr(llm, "load_dotenv", lambda: None)
    return names


def test_gemini_fallbacks_skip_the_main_model(made, monkeypatch):
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "lite-a, main ,lite-b")
    assert llm.fallback_llms("gemini", "main") == ["lite-a", "lite-b"]


def test_ollama_has_no_fallbacks(made):
    assert llm.fallback_llms("ollama", "qwen2.5:7b") == []
    assert made == []


def test_default_model_reads_env(monkeypatch):
    monkeypatch.setattr(llm, "load_dotenv", lambda: None)
    monkeypatch.setenv("OLLAMA_CHAT_MODEL", "qwen2.5:3b")
    assert llm.default_model("ollama") == "qwen2.5:3b"
    with pytest.raises(ValueError, match="provider"):
        llm.default_model("openai")


@pytest.mark.parametrize(
    "level,expected",
    [
        ("low", {"thinking_config": {"thinking_level": "low"}}),
        (" HIGH ", {"thinking_config": {"thinking_level": "high"}}),
        ("off", {"thinking_budget": 0}),
        ("default", {}),
    ],
)
def test_thinking_options(level, expected):
    assert llm.thinking_options(level) == expected


def test_unknown_thinking_level_raises():
    with pytest.raises(ValueError, match="GEMINI_THINKING"):
        llm.thinking_options("fast")


def test_default_fallbacks_are_two_more_models(made, monkeypatch):
    monkeypatch.delenv("GEMINI_FALLBACK_MODELS", raising=False)
    monkeypatch.setattr(llm, "setting", lambda name, default=None: default)
    assert llm.fallback_llms("gemini", "gemini-3.5-flash-lite") == [
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash",
    ]
