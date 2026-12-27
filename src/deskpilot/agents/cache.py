"""Deterministic SQLite-backed cache for agent role outputs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any


def build_cache_key(
    snapshot_id: str,
    model: str,
    tool_version: str,
    prompt_version: str,
    role: str,
    canonical_input: dict[str, Any],
    *,
    provider_name: str = "",
    is_simulated: bool | None = None,
) -> str:
    """Compute SHA-256 cache key from versioned agent invocation metadata."""
    payload = {
        "snapshot_id": snapshot_id,
        "provider_name": provider_name,
        "is_simulated": is_simulated,
        "model": model,
        "tool_version": tool_version,
        "prompt_version": prompt_version,
        "role": role,
        "input": canonical_input,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class AgentCache:
    """Minimal stdlib SQLite cache tracking deterministic hits and misses."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS agent_cache ("
            "cache_key TEXT PRIMARY KEY, "
            "payload_json TEXT NOT NULL)"
        )
        self._conn.commit()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM agent_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if row is None:
                self.misses += 1
                return None
            self.hits += 1
        data: Any = json.loads(row[0])
        if not isinstance(data, dict):
            raise ValueError("Cached payload must be a JSON object.")
        return data

    def put(self, key: str, value: dict[str, Any]) -> None:
        serialized = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO agent_cache (cache_key, payload_json) VALUES (?, ?)",
                (key, serialized),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> AgentCache:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
