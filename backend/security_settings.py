"""Session security settings that administrators change on the Users & permissions page.

* idle_timeout_minutes   sign a user out after this much inactivity (default 30)
* idle_warning_seconds   show the "Are you still there?" warning this long before
* session_max_hours      sign everyone out after this long, active or not

Stored in ``data/security_settings.json`` when the app runs normally; tests and
demos without a path keep them in memory. Values outside the allowed ranges are
refused, so a typo can never switch the protection off.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

DEFAULT_IDLE_MINUTES = 30
IDLE_MINUTES_RANGE = (5, 240)
WARNING_SECONDS_RANGE = (30, 300)
SESSION_HOURS_RANGE = (1, 24)


class SecuritySettingsError(ValueError):
    """A value is out of range (the message is shown to the administrator)."""


class SecuritySettings:
    def __init__(self, path: Path | str | None, idle_seconds: int, warning_seconds: int, session_seconds: int):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        # Defaults: from config/app_config.json (session.*), which keep working as the initial values.
        self._values = {
            "idle_timeout_minutes": max(IDLE_MINUTES_RANGE[0], round(idle_seconds / 60)) if idle_seconds else DEFAULT_IDLE_MINUTES,
            "idle_warning_seconds": min(max(warning_seconds or 60, WARNING_SECONDS_RANGE[0]), WARNING_SECONDS_RANGE[1]),
            "session_max_hours": min(max(round((session_seconds or 3600) / 3600), SESSION_HOURS_RANGE[0]), SESSION_HOURS_RANGE[1]),
            "updated_by": None, "updated_at": None,
        }
        if self.path and self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                self._values.update(self.clean(stored, partial=True))
                self._values.update({key: stored.get(key) for key in ("updated_by", "updated_at")})
            except (OSError, ValueError, SecuritySettingsError):
                pass                                        # a damaged file never weakens the defaults

    @staticmethod
    def clean(raw: dict[str, Any], partial: bool = False) -> dict[str, int]:
        checks = {
            "idle_timeout_minutes": (IDLE_MINUTES_RANGE, "Sign out after inactivity", "minutes"),
            "idle_warning_seconds": (WARNING_SECONDS_RANGE, "Warning before sign-out", "seconds"),
            "session_max_hours": (SESSION_HOURS_RANGE, "Maximum session length", "hours"),
        }
        clean: dict[str, int] = {}
        for key, ((low, high), label, unit) in checks.items():
            if key not in raw:
                if partial:
                    continue
                raise SecuritySettingsError(f"{label} is required.")
            try:
                value = int(raw[key])
            except (TypeError, ValueError):
                raise SecuritySettingsError(f"{label}: enter a whole number of {unit}.") from None
            if not low <= value <= high:
                raise SecuritySettingsError(f"{label} must be between {low} and {high} {unit}.")
            clean[key] = value
        if "idle_timeout_minutes" in clean and "idle_warning_seconds" in clean \
                and clean["idle_warning_seconds"] * 2 > clean["idle_timeout_minutes"] * 60:
            raise SecuritySettingsError("The warning must be at most half of the inactivity time.")
        return clean

    def values(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._values)

    def save(self, raw: dict[str, Any], user: str | None, when: str) -> dict[str, Any]:
        clean = self.clean(raw)
        with self._lock:
            self._values.update(clean, updated_by=user, updated_at=when)
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False, suffix=".tmp") as handle:
                    json.dump(self._values, handle, indent=2)
                    temp = handle.name
                os.replace(temp, self.path)
            return dict(self._values)

    # Seconds, as the session code uses them.
    @property
    def idle_seconds(self) -> int:
        return int(self._values["idle_timeout_minutes"]) * 60

    @property
    def warning_seconds(self) -> int:
        return int(self._values["idle_warning_seconds"])

    @property
    def session_seconds(self) -> int:
        return int(self._values["session_max_hours"]) * 3600
