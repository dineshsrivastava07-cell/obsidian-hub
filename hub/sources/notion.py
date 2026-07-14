"""Notion source. Uses API version 2025-09-03 (data sources).

Breaking change since 2025-09-03: a database is a container of one or more
*data sources*, and queries hit /v1/data_sources/{id}/query rather than
/v1/databases/{id}/query. This client resolves a database_id to its data
source(s) automatically, so callers keep passing the familiar database id.

Auth: internal integration token (ntn_...). Share the target databases/pages
with the integration in the Notion UI first.
"""
from __future__ import annotations

from typing import Any, Iterator

import httpx

API = "https://api.notion.com/v1"
VERSION = "2025-09-03"


class Notion:
    def __init__(self, token: str, timeout: float = 30.0):
        self._client = httpx.Client(
            base_url=API,
            headers={
                "Authorization": f"Bearer {token}",
                "Notion-Version": VERSION,
                "Content-Type": "application/json",
            },
            timeout=timeout,
        )

    def data_source_ids(self, database_id: str) -> list[str]:
        r = self._client.get(f"/databases/{database_id}")
        r.raise_for_status()
        return [ds["id"] for ds in r.json().get("data_sources", [])]

    def query_database(self, database_id: str, filter_: dict | None = None,
                       sorts: list[dict] | None = None) -> Iterator[dict]:
        """Yield pages across all data sources of a database (paginated)."""
        for ds_id in self.data_source_ids(database_id):
            yield from self._query_data_source(ds_id, filter_, sorts)

    def _query_data_source(self, ds_id: str, filter_: dict | None,
                           sorts: list[dict] | None) -> Iterator[dict]:
        cursor: str | None = None
        while True:
            body: dict[str, Any] = {"page_size": 100}
            if filter_:
                body["filter"] = filter_
            if sorts:
                body["sorts"] = sorts
            if cursor:
                body["start_cursor"] = cursor
            r = self._client.post(f"/data_sources/{ds_id}/query", json=body)
            r.raise_for_status()
            data = r.json()
            yield from data.get("results", [])
            if not data.get("has_more"):
                return
            cursor = data.get("next_cursor")

    @staticmethod
    def plain_title(page: dict) -> str:
        for prop in (page.get("properties") or {}).values():
            if prop.get("type") == "title":
                return "".join(t.get("plain_text", "") for t in prop["title"])
        return ""

    @staticmethod
    def normalize_page(page: dict) -> dict:
        return {
            "id": f"notion-{page['id'][:8]}",
            "title": Notion.plain_title(page) or "Untitled",
            "url": page.get("url"),
            "done": False,
            "updated_at": page.get("last_edited_time"),
        }

    def close(self) -> None:
        self._client.close()
