"""Ollama source — queries local Ollama daemon for installed models.

WHAT: New source module that calls the Ollama REST API to list installed models.
WHY: Enables sync_dsr_lab to auto-populate model notes in the vault so the
     DSR-AI-Lab-Hub Dataview dashboard (type: model) shows real data.
INTERFACE: OllamaModels.list_models() -> list[dict] with keys:
           name, size_gb, family, role
CONVENTIONS: Match the httpx pattern used in linear.py; stateless, no auth.
ASSERTIONS: Returns empty list on error (never raises); caller handles zero-model case.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger("hub.sources.ollama")

# Map model name prefixes to their tier-system role label
_ROLE_MAP: dict[str, str] = {
    "gemma4:e4b": "T1 executor (on-demand)",
    "gemma4:26b": "T2/T3 executor (always warm)",
    "nomic-embed-text": "embedding",
    "qwen3": "T-CLOUD primary",
    "gemma4:31b": "T-CLOUD fallback",
}


def _role(name: str) -> str:
    for prefix, role in _ROLE_MAP.items():
        if name.startswith(prefix):
            return role
    return "general"


class OllamaModels:
    """Thin wrapper around the Ollama /api/tags REST endpoint."""

    def __init__(
        self,
        base_url: str = "http://host.docker.internal:11434",
        timeout: float = 10.0,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout

    def list_models(self) -> list[dict]:
        """Return list of model dicts.

        Each dict has keys: name (str), size_arg (float), family (str), role (str).
        Returns [] on any error so callers can degrade gracefully.
        """
        try:
            with httpx.Client(timeout=self._timeout) as client:
                r = client.get(f"{self._base}/api/tags")
                r.raise_for_status()
            models = r.json().get("models", [])
        except Exception as exc:
            log.warning("Ollama /api/tags failed: %s", exc)
            return []

        result: list[dict] = []
        for m in models:
            name = m.get("name", "unknown")
            size_bytes = m.get("size", 0)
            size_gb = round(size_bytes / 1e9, 1)
            family = m.get("details", {}).get("family", "")
            result.append(
                {
                    "name": name,
                    "size_gb": size_gb,
                    "family": family,
                    "role": _role(name),
                }
            )
        return result
