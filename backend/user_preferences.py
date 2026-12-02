"""Per-user view preferences (for example which Control Center sections are shown).

Stored in ``data/user_preferences.json`` as ``{username: {key: value}}``. Only known
keys are accepted and every value is cleaned, so a browser can never store
arbitrary data here.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

# Control Center sections a user can show or hide.
CONTROL_CENTER_WIDGETS = (
    "status", "service_engine", "service_database", "service_sftp",
    "today", "activity", "facts", "recent",
)
REFRESH_CHOICES = (0, 30, 60, 300)
ACTIVITY_PERIODS = ("day", "week", "month")
ACTIVITY_VIEWS = ("chart", "simple")
CONTROL_CENTER_DEFAULT = {"hidden": [], "refresh_seconds": 60, "activity_period": "day", "activity_view": "chart"}


def clean_control_center(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    hidden = raw.get("hidden") if isinstance(raw.get("hidden"), list) else []
    refresh = raw.get("refresh_seconds", CONTROL_CENTER_DEFAULT["refresh_seconds"])
    try:
        refresh = int(refresh)
    except (TypeError, ValueError):
        refresh = CONTROL_CENTER_DEFAULT["refresh_seconds"]
    return {
        "hidden": [widget for widget in CONTROL_CENTER_WIDGETS if widget in hidden],
        "refresh_seconds": refresh if refresh in REFRESH_CHOICES else CONTROL_CENTER_DEFAULT["refresh_seconds"],
        "activity_period": raw.get("activity_period") if raw.get("activity_period") in ACTIVITY_PERIODS else "day",
        "activity_view": raw.get("activity_view") if raw.get("activity_view") in ACTIVITY_VIEWS else "chart",
    }


def clean_case_filters(raw: Any) -> dict[str, Any]:
    """Which Case results filter fields a user shows, in their order.

    The default filters are the main filters: always shown, first, and not removable. A user may add
    extra fields after them ("custom": true); lists saved before the flag existed get the defaults only."""
    from .case_filters import DEFAULT_FIELDS, clean_field_list
    raw = raw if isinstance(raw, dict) else {}
    extras = [field for field in clean_field_list(raw.get("fields")) if field not in DEFAULT_FIELDS]         if raw.get("custom") else []
    return {"fields": [*DEFAULT_FIELDS, *extras], "custom": bool(extras)}


def clean_case_table(raw: Any) -> dict[str, Any]:
    """Which Case results table columns a user shows, and rows per page."""
    from .case_filters import clean_table_prefs
    return clean_table_prefs(raw)


CLEANERS: dict[str, tuple[Callable[[Any], dict[str, Any]], dict[str, Any]]] = {
    "control-center": (clean_control_center, CONTROL_CENTER_DEFAULT),
    "case-filters": (clean_case_filters, {"custom": False}),
    "case-table": (clean_case_table, {}),
}


class UserPreferences:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    @staticmethod
    def _check_key(key: str) -> None:
        if key not in CLEANERS:
            raise KeyError(key)

    def get(self, username: str, key: str) -> dict[str, Any]:
        self._check_key(key)
        cleaner, default = CLEANERS[key]
        stored = (self._read().get(username.lower()) or {}).get(key)
        return cleaner(stored) if stored is not None else cleaner(dict(default))

    def set(self, username: str, key: str, value: Any) -> dict[str, Any]:
        self._check_key(key)
        cleaner, _ = CLEANERS[key]
        clean = cleaner(value)
        with self._lock:
            data = self._read()
            data.setdefault(username.lower(), {})[key] = clean
            self._write(data)
        return clean
