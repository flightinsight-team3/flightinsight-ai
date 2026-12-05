"""Ollama health check with a fake HTTP session. No network."""

import requests

from app import settings
from app.agent.health import check_ollama


class FakeResponse:
    def __init__(self, models):
        self.models = models

    def raise_for_status(self):
        pass

    def json(self):
        return {"models": [{"name": name} for name in self.models]}


class FakeSession:
    def __init__(self, models=(), error=None):
        self.models, self.error, self.urls = models, error, []

    def get(self, url, timeout):
        self.urls.append(url)
        if self.error:
            raise self.error
        return FakeResponse(self.models)


def check(**kw):
    return check_ollama("http://ollama:11434/", "nomic-embed-text", **kw)


def test_ready_when_the_model_is_there():
    session = FakeSession(["nomic-embed-text:latest", "qwen2.5:7b"])
    result = check(session=session)
    assert result.ok
    assert session.urls == ["http://ollama:11434/api/tags"]


def test_local_ollama_not_running_says_start_the_app():
    session = FakeSession(error=requests.ConnectionError())
    result = check_ollama("http://localhost:11434", "nomic-embed-text", session=session)
    assert not result.ok and "Start the Ollama app" in result.message


def test_slow_start_is_reported_as_starting_up():
    result = check(session=FakeSession(error=requests.Timeout()))
    assert not result.ok and "starting up" in result.message


def test_missing_model_says_how_to_pull_it():
    result = check(session=FakeSession(["qwen2.5:7b"]))
    assert not result.ok and "ollama pull nomic-embed-text" in result.message


def test_cloud_service_that_cannot_be_reached_does_not_say_start_the_app():
    session = FakeSession(error=requests.ConnectionError())
    result = check_ollama("https://ollama.example.io", "nomic-embed-text", session=session)
    assert not result.ok and "cannot be reached" in result.message


def test_embedding_url_prefers_embedding_base_url(monkeypatch):
    monkeypatch.setattr(settings, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    assert settings.embedding_url() == "http://localhost:11434"
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434/")
    assert settings.embedding_url() == "http://ollama:11434"
    monkeypatch.setenv("EMBEDDING_BASE_URL", "https://ollama.example.io/")
    assert settings.embedding_url() == "https://ollama.example.io"
