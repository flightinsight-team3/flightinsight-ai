"""Quick checks the UI runs before anyone asks a question, so a missing service shows up as a
clear message instead of a failed answer a minute later.

On a laptop the usual cause is that the Ollama app is closed. In the cloud it can be a cold
start (the container scaled to zero and is loading the model), a crash, or a wrong address.
"""

from __future__ import annotations

from dataclasses import dataclass

import requests

from app.settings import embedding_url, load_dotenv, setting
from etl.embeddings import DEFAULT_MODEL

TIMEOUT = 5  # seconds; a cold-starting container may need longer, the UI then says so
SLOW = (
    "The embedding service at {url} is slow to respond. If it runs in the cloud it may be "
    "starting up; try again in a minute."
)
DOWN = (
    "The embedding service (Ollama) at {url} is not running. Start the Ollama app, then "
    "reload this page. Safety report search is unavailable until then."
)
UNREACHABLE = (
    "The embedding service at {url} cannot be reached. Check EMBEDDING_BASE_URL and your "
    "network, then reload this page. Safety report search is unavailable until then."
)
NO_MODEL = "Ollama is running but has no '{model}' model. Run: ollama pull {model}"


@dataclass
class Check:
    ok: bool
    message: str


def check_ollama(base_url: str | None = None, model: str | None = None, session=None) -> Check:
    """Is the embedding service reachable, and does it have the embedding model?"""
    load_dotenv()
    base_url = (base_url or embedding_url()).rstrip("/")
    model = model or setting("EMBEDDING_MODEL", DEFAULT_MODEL)
    http = session or requests
    try:
        response = http.get(f"{base_url}/api/tags", timeout=TIMEOUT)
        response.raise_for_status()
    except requests.Timeout:
        return Check(False, SLOW.format(url=base_url))
    except requests.RequestException:
        local = "localhost" in base_url or "127.0.0.1" in base_url
        return Check(False, (DOWN if local else UNREACHABLE).format(url=base_url))
    names = {m.get("name", "").split(":")[0] for m in response.json().get("models", [])}
    if model.split(":")[0] not in names:
        return Check(False, NO_MODEL.format(model=model))
    return Check(True, f"Embedding service ready ({model} at {base_url}).")
