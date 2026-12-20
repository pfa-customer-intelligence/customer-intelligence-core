"""Client LLM local (Ollama) : ``/api/chat`` avec sortie contrainte par schéma JSON."""

from typing import Any, Protocol

import httpx


# Borne la longueur générée (deux champs courts) : un modèle qui divague ne bloque pas le run.
NUM_PREDICT = 512


class LLMUnavailable(Exception):
    """Ollama injoignable, en erreur ou trop lent : aucune réponse exploitable."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class LLMClient(Protocol):
    model: str

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any], timeout: float) -> str:
        """Renvoie le contenu brut de la réponse (chaîne JSON attendue)."""


class OllamaClient:
    """Appel synchrone de ``POST /api/chat`` (température 0, ``format`` = schéma JSON)."""

    def __init__(self, base_url: str, model: str, timeout: float):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any], timeout: float) -> str:
        payload = {"model": self.model, "messages": messages, "format": schema, "stream": False,
                   "options": {"temperature": 0, "num_predict": NUM_PREDICT}}
        try:
            response = httpx.post(f"{self.base_url}/api/chat", json=payload, timeout=min(timeout, self.timeout))
        except httpx.TimeoutException as exc:
            raise LLMUnavailable("llm_timeout") from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailable("llm_unavailable") from exc
        if response.status_code >= 400:
            raise LLMUnavailable("llm_error")
        try:
            content = response.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMUnavailable("llm_error") from exc
        if not isinstance(content, str):
            raise LLMUnavailable("llm_error")
        return content


def build_client(settings) -> LLMClient:
    """Client configuré par ``OLLAMA_BASE_URL``, ``OLLAMA_MODEL`` et ``OLLAMA_TIMEOUT_SECONDS``."""
    return OllamaClient(settings.ollama_base_url, settings.ollama_model, settings.ollama_timeout_seconds)
