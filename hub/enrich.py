"""LLM enrichment via Ollama's OpenAI-compatible-ish chat API.

Local by default (host.docker.internal:11434). Provider-neutral: point base_url
at any OpenAI-compatible /v1 gateway and swap the client if you prefer cloud.
Models are configurable; a 7-8B general model handles summarisation well, and
JSON-mode is used for structured action extraction.
"""
from __future__ import annotations

import json

import httpx


class Ollama:
    def __init__(self, base_url: str, model: str, timeout: float = 120.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._client = httpx.Client(timeout=timeout)

    def _chat(self, system: str, user: str, json_mode: bool = False) -> str:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {"temperature": 0.2},
        }
        if json_mode:
            body["format"] = "json"
        r = self._client.post(f"{self.base_url}/api/chat", json=body)
        r.raise_for_status()
        return r.json()["message"]["content"].strip()

    # ------------------------------------------------------------- meetings
    def summarize_meeting(self, title: str, notes: str, transcript: str = "") -> str:
        src = notes
        if transcript:
            src += f"\n\n---\nTranscript (excerpt):\n{transcript[:6000]}"
        return self._chat(
            "You summarise meeting notes for an executive's daily log. "
            "Three to five tight bullets: decisions, key points, open questions. "
            "No preamble.",
            f"Meeting: {title}\n\n{src[:12000]}",
        )

    def extract_actions(self, title: str, notes: str, transcript: str = "") -> list[dict]:
        src = (notes + "\n\n" + transcript)[:12000]
        raw = self._chat(
            "Extract action items from meeting content. Return JSON only: "
            '{"actions":[{"task":"...","owner":"...|null","due":"YYYY-MM-DD|null"}]}. '
            "Only concrete commitments. Empty list if none.",
            f"Meeting: {title}\n\n{src}",
            json_mode=True,
        )
        try:
            return json.loads(raw).get("actions", [])
        except (json.JSONDecodeError, AttributeError):
            return []

    # --------------------------------------------------------------- rollups
    def daily_rollup(self, day_markdown: str) -> str:
        return self._chat(
            "You write a short end-of-day executive rollup from a daily note. "
            "Format: 2-3 line narrative of what moved, then 'Tomorrow:' with up "
            "to 3 priorities inferred from open tasks. No fluff.",
            day_markdown[:14000],
        )

    def weekly_review(self, dailies_markdown: str) -> str:
        return self._chat(
            "You write a weekly review from a week of daily notes. Sections: "
            "Themes, Shipped, Slipped, Decisions, Next week. Terse, concrete.",
            dailies_markdown[:24000],
        )

    def daily_brief(self, context: str) -> str:
        """Synthesise a structured Daily Brief from all connected sources."""
        return self._chat(
            "You are a personal executive assistant. Produce a concise Daily Brief "
            "with exactly these sections (use the emoji headers as shown):\n\n"
            "### 🎯 Top Priorities\n"
            "3–5 bullets: most urgent/important items inferred from the full context.\n\n"
            "### 📅 Schedule\n"
            "Each meeting on one line: time, title, one-line prep note if relevant.\n\n"
            "### 📧 Action Emails\n"
            "Only emails needing a reply or decision. Skip FYI, OTP, HR automated mails.\n\n"
            "### 📁 Drive\n"
            "Files that may need review or action today.\n\n"
            "### 🛠 Dev & Projects\n"
            "Coding tasks and open project items from git + tasks.\n\n"
            "### ⚡ Quick Wins\n"
            "Items clearable in under 5 minutes.\n\n"
            "Rules: terse bullets only, no preamble, no section if data is empty.",
            context[:16000],
        )

    def condense(self, instruction: str, text: str) -> str:
        """Generic terse summarisation for arbitrary source text."""
        return self._chat(instruction, text[:14000])

    def close(self) -> None:
        self._client.close()
