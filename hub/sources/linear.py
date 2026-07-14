"""Linear source. GraphQL for reads/writes, plus webhook payload normalisation.

Auth: a personal API key (Settings -> API -> Personal API keys), sent as the
Authorization header. GraphQL endpoint: https://api.linear.app/graphql.
"""
from __future__ import annotations

from typing import Any

import httpx

ENDPOINT = "https://api.linear.app/graphql"

_MY_ISSUES = """
query MyIssues($after: DateTimeOrDuration) {
  viewer {
    assignedIssues(
      first: 100
      filter: { updatedAt: { gt: $after }, state: { type: { neq: "canceled" } } }
      orderBy: updatedAt
    ) {
      nodes {
        id identifier title url priorityLabel updatedAt
        dueDate
        state { name type }
        project { name }
      }
    }
  }
}
"""

_CREATE = """
mutation Create($input: IssueCreateInput!) {
  issueCreate(input: $input) { success issue { id identifier url } }
}
"""


class Linear:
    def __init__(self, api_key: str, timeout: float = 30.0):
        self._client = httpx.Client(
            base_url=ENDPOINT,
            headers={"Authorization": api_key, "Content-Type": "application/json"},
            timeout=timeout,
        )

    def _gql(self, query: str, variables: dict | None = None) -> dict:
        r = self._client.post("", json={"query": query, "variables": variables or {}})
        r.raise_for_status()
        payload = r.json()
        if payload.get("errors"):
            raise RuntimeError(f"Linear GraphQL error: {payload['errors']}")
        return payload["data"]

    def my_issues(self, updated_after: str | None = None) -> list[dict]:
        """Return normalized tasks assigned to the authenticated user."""
        after = updated_after or "-P14D"  # ISO-8601 duration: last 14 days
        data = self._gql(_MY_ISSUES, {"after": after})
        nodes = data["viewer"]["assignedIssues"]["nodes"]
        return [self._normalize(n) for n in nodes]

    def create_issue(self, team_id: str, title: str, description: str = "") -> dict:
        data = self._gql(_CREATE, {"input": {
            "teamId": team_id, "title": title, "description": description,
        }})
        return data["issueCreate"]

    @staticmethod
    def _normalize(n: dict[str, Any]) -> dict:
        state_type = (n.get("state") or {}).get("type")
        return {
            "id": f"linear-{n['identifier']}",
            "title": f"[{n['identifier']}] {n['title']}",
            "url": n.get("url"),
            "done": state_type in ("completed", "canceled"),
            "due": n.get("dueDate"),
            "priority": n.get("priorityLabel") or None,
            "project": (n.get("project") or {}).get("name"),
            "updated_at": n.get("updatedAt"),
        }

    @staticmethod
    def normalize_webhook(body: dict) -> dict | None:
        """Linear webhook -> normalized task. body has action + data + type."""
        if body.get("type") != "Issue":
            return None
        d = body.get("data") or {}
        ident = d.get("identifier")
        if not ident:
            return None
        state_type = (d.get("state") or {}).get("type")
        return {
            "action": body.get("action"),  # create | update | remove
            "id": f"linear-{ident}",
            "title": f"[{ident}] {d.get('title', '')}",
            "url": d.get("url"),
            "done": state_type in ("completed", "canceled"),
            "due": d.get("dueDate"),
            "priority": d.get("priorityLabel") or None,
            "project": (d.get("project") or {}).get("name"),
        }

    def close(self) -> None:
        self._client.close()
