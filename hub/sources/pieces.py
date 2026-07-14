"""Pieces long-term memory source (optional).

Pieces OS runs locally and captures your workstream on-device (LTM-2.7 engine):
code you copy, files you view, terminal and browser activity. We pull the day's
work context from it and summarise it with the hub's *own* local model, so
nothing leaves the machine — Pieces' built-in AI summaries otherwise run in
Pieces' cloud (PiecesOS >= 12.4.0).

Local ports: macOS/Windows http://localhost:1000, Linux http://localhost:5323.
From the container, reach the host via host.docker.internal:1000.

The LTM / Copilot query surface shifts across PiecesOS versions, so the query
method is intentionally thin and defensive. Validate it once against your
installed version (see CLAUDE.md); the rest of the pipeline does not depend on
its internals — it only needs a block of text back.
"""
from __future__ import annotations

import datetime as dt
import logging

log = logging.getLogger("hub.pieces")

DEFAULT_HOST = "http://host.docker.internal:1000"


def _coerce_text(resp) -> str:
    """Normalise whatever the SDK returns (str, object, iterator) to text."""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    # streaming iterator of chunks
    if hasattr(resp, "__iter__") and not isinstance(resp, (bytes, dict)):
        parts = []
        for chunk in resp:
            parts.append(chunk if isinstance(chunk, str) else
                         getattr(chunk, "text", "") or str(chunk))
        return "".join(parts)
    for attr in ("text", "answer", "message", "content"):
        val = getattr(resp, attr, None)
        if isinstance(val, str):
            return val
    return str(resp)


class Pieces:
    def __init__(self, host: str = DEFAULT_HOST):
        self.host = host.rstrip("/")
        self._client = None

    def health(self) -> bool:
        try:
            import httpx
            r = httpx.get(f"{self.host}/.well-known/health", timeout=5)
            return r.status_code == 200 and "ok" in r.text.lower()
        except Exception as e:  # noqa: BLE001
            log.warning("pieces health check failed: %s", e)
            return False

    def _wrapper(self):
        if self._client is None:
            try:
                from pieces_os_client.wrapper import PiecesClient  # lazy import
            except ImportError as e:
                raise RuntimeError(
                    "pieces_os_client not installed. `pip install pieces_os_client` "
                    "or set pieces.enabled: false"
                ) from e
            self._client = PiecesClient(host=self.host)
        return self._client

    def workstream_context(self, date: dt.date) -> str:
        """Ask the local LTM what you worked on. Returns raw text, best-effort.

        NOTE: the copilot method name varies by SDK version — this probes the
        common ones. If it returns empty against your install, pin the exact
        call here (see CLAUDE.md, validate step).
        """
        client = self._wrapper()
        question = (
            f"List what I worked on on {date.isoformat()}: projects, code files, "
            "and research. Facts only, terse bullets, no preamble."
        )
        try:
            copilot = getattr(client, "copilot", client)
            for name in ("stream_question", "ask", "question", "ask_question"):
                fn = getattr(copilot, name, None)
                if callable(fn):
                    return _coerce_text(fn(question)).strip()
            log.warning("no known copilot query method on this SDK version")
            return ""
        except Exception as e:  # noqa: BLE001
            log.warning("pieces LTM query failed: %s", e)
            return ""
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
