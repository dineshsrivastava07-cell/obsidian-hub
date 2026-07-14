"""Configuration loading. YAML file with ${ENV} interpolation."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ENV_RE = re.compile(r"\$\{([A-Z0-9_]+)(?::-(.*?))?\}")


def _interpolate(value: Any) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match) -> str:
            return os.environ.get(m.group(1), m.group(2) or "")
        return _ENV_RE.sub(repl, value)
    if isinstance(value, dict):
        return {k: _interpolate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate(v) for v in value]
    return value


@dataclass
class Config:
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        data = yaml.safe_load(Path(path).read_text()) or {}
        return cls(raw=_interpolate(data))

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    # convenience accessors -------------------------------------------------
    @property
    def vault_path(self) -> Path:
        return Path(self.get("vault.path")).expanduser()

    @property
    def timezone(self) -> str:
        return self.get("timezone", "UTC")

    @property
    def ollama_base(self) -> str:
        return self.get("ollama.base_url", "http://host.docker.internal:11434")

    @property
    def ollama_model(self) -> str:
        return self.get("ollama.model", "gemma4:e4b")
