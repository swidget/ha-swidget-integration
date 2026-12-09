"""Helpers for reading/writing sparse ``device_config`` paths."""

from __future__ import annotations

from typing import Any


def get_config_path(config: dict[str, Any] | None, path: tuple[str, ...]) -> Any:
    """Return the value at ``path``, or None when any segment is missing."""
    value: Any = config
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def config_payload(path: tuple[str, ...], value: Any) -> dict[str, Any]:
    """Build the nested sparse payload for one config leaf."""
    payload: dict[str, Any] = {}
    cursor = payload
    for key in path[:-1]:
        cursor = cursor.setdefault(key, {})
    cursor[path[-1]] = value
    return payload
