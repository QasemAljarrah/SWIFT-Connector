"""Glue between Local Country Detection, the database and the screening pipeline.

Settings live in the ``country_detection_settings`` table with a local copy in
``config/local_country_detection.json`` (used when PostgreSQL is unavailable).
The compiled reference index is cached for a few minutes and rebuilt when the
settings, aliases or risk list change.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR
from .country_detection import (ACTIONS, BUILTIN_ALIASES, DEFAULT_SETTINGS, SOURCES, CountryIndex, brief,
                                build_index, clean_settings, detect_countries, normalize)

logger = logging.getLogger("swift_connector.diagnostics")

SETTINGS_FILE = CONFIG_DIR / "local_country_detection.json"
INDEX_TTL_SECONDS = 300
ALIAS_TYPES = ("NAME", "CITY", "DEMONYM", "CODE")


class CountryDetectionService:
    def __init__(self, database: Any, settings_path: Path | None = None):
        # ``database`` may be a callable returning the current store (it is replaced
        # when the operator switches database in the Control Center).
        self._database = database
        self.settings_path = settings_path or SETTINGS_FILE
        self._settings: dict[str, Any] | None = None
        self._storage = "file"
        self._index: CountryIndex | None = None
        self._reference: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._bic_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}

    @property
    def database(self) -> Any:
        return self._database() if callable(self._database) else self._database

    # ── settings ────────────────────────────────────────────────────────────
    def _read_file(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write_file(self, config: dict[str, Any]) -> None:
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            self.settings_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("country_settings_file_not_written error=%s", exc)

    def settings(self, refresh: bool = False) -> dict[str, Any]:
        if self._settings is not None and not refresh:
            return self._settings
        stored = None
        try:
            stored = self.database.load_country_settings()
            self._storage = "database"
        except Exception as exc:  # DatabaseUnavailable or a missing method on test doubles
            logger.info("country_settings_from_file reason=%s", exc)
            self._storage = "file"
        if stored is None:
            stored = self._read_file()
        self._settings = clean_settings(stored if stored is not None else DEFAULT_SETTINGS)
        return self._settings

    def save_settings(self, raw: dict[str, Any], user: str | None = None) -> dict[str, Any]:
        config = clean_settings(raw)
        self._write_file(config)
        try:
            self.database.save_country_settings(config, user)
            self._storage = "database"
        except Exception as exc:
            logger.warning("country_settings_saved_to_file_only reason=%s", exc)
            self._storage = "file"
        self._settings = config
        return config

    @property
    def storage(self) -> str:
        return self._storage

    # ── reference index ─────────────────────────────────────────────────────
    def invalidate(self) -> None:
        self._index = None
        self._bic_cache.clear()

    def _lookup_bic(self, bic: str) -> dict[str, Any] | None:
        """BIC directory lookup with a 10-minute cache (the directory rarely changes)."""
        cached = self._bic_cache.get(bic)
        if cached and time.time() - cached[0] < 600:
            return cached[1]
        lookup = getattr(self.database, "lookup_bic", None)
        detail = lookup(bic) if lookup else None
        if len(self._bic_cache) > 5000:
            self._bic_cache.clear()
        self._bic_cache[bic] = (time.time(), detail)
        return detail

    def index(self, force: bool = False) -> CountryIndex:
        with self._lock:
            if self._index is not None and not force and time.time() - self._index.built_at < INDEX_TTL_SECONDS:
                return self._index
            reference = self.database.country_reference()
            try:
                aliases = self.database.list_country_aliases()
            except Exception as exc:
                logger.warning("country_aliases_unavailable reason=%s", exc)
                aliases = []
            self._reference = {**reference, "custom_alias_count": len(aliases)}
            self._index = build_index(reference["risk"], reference["known"], aliases, reference["cities"])
            return self._index

    def overview(self) -> dict[str, Any]:
        """Reference-data summary shown on the configuration page."""
        index = self.index()
        categories: dict[str, dict[str, Any]] = {}
        for row in index.risk.values():
            name = str(row.get("risk_category") or "Uncategorised")
            entry = categories.setdefault(name, {"category": name, "count": 0, "levels": set()})
            entry["count"] += 1
            entry["levels"].add(str(row.get("risk_level") or "").upper())
        return {
            "risk_countries": len(index.risk),
            "known_countries": len(index.country_names),
            "aliases": index.alias_count,
            "cities": index.city_count,
            "custom_aliases": self._reference.get("custom_alias_count", 0),
            "builtin_alias_countries": sorted(code for code in BUILTIN_ALIASES if code in index.risk),
            "has_risk_table": self._reference.get("has_risk_table", False),
            "has_bic_table": self._reference.get("has_bic_table", False),
            "categories": [{**value, "levels": sorted(level for level in value["levels"] if level)}
                           for value in sorted(categories.values(), key=lambda item: -item["count"])],
            "countries": sorted(({"iso2": code, "name": index.name(code), "category": row.get("risk_category")}
                                 for code, row in index.risk.items()), key=lambda item: item["name"]),
            # Every country the reference data knows, for the "Excluded countries" picker.
            "all_countries": sorted(({"iso2": code, "name": index.name(code), "on_list": code in index.risk,
                                      "category": (index.risk.get(code) or {}).get("risk_category")}
                                     for code in set(index.country_names) | set(index.risk)),
                                    key=lambda item: item["name"]),
            "sources": SOURCES,
            "actions": ACTIONS,
            "built_at": index.built_at,
        }

    # ── detection ───────────────────────────────────────────────────────────
    def detect(self, raw_message: str, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        config = clean_settings(settings) if settings is not None else self.settings()
        if not config["enabled"]:
            return {"enabled": False, "hits": [], "countries": [], "action": None, "headline": ""}
        return detect_countries(raw_message, self.index(), config, self._lookup_bic)

    def screen(self, raw_message: str, message_id: int | None, message_type: str | None) -> dict[str, Any] | None:
        """Pipeline entry point: detect, store the hits and return the report (None when switched off)."""
        try:
            report = self.detect(raw_message)
        except Exception as exc:
            logger.exception("country_detection_failed message_id=%s", message_id)
            return {"enabled": True, "error": f"Country detection failed ({type(exc).__name__}): {exc}",
                    "hits": [], "countries": [], "action": None, "headline": ""}
        if not report.get("enabled"):
            return None
        if report.get("hits"):
            reference = re.search(r":20:([^\r\n]+)", raw_message or "")
            try:
                self.database.record_country_detections(
                    message_id, message_type, reference.group(1).strip() if reference else None, report["hits"])
            except Exception as exc:
                logger.warning("country_detection_not_recorded message_id=%s reason=%s", message_id, exc)
        return report

    # ── aliases ─────────────────────────────────────────────────────────────
    def add_alias(self, iso2: str, alias: str, alias_type: str, user: str | None = None) -> dict[str, Any]:
        iso2 = (iso2 or "").strip().upper()
        alias = re.sub(r"\s+", " ", (alias or "").strip())
        alias_type = (alias_type or "NAME").upper()
        normalized = normalize(alias)
        if not re.fullmatch(r"[A-Z]{2}", iso2):
            raise ValueError("Choose the country (ISO alpha-2 code).")
        if alias_type not in ALIAS_TYPES:
            raise ValueError("Alias type must be NAME, CITY, DEMONYM or CODE.")
        if len(normalized.replace(" ", "")) < 3:
            raise ValueError("The alias must have at least 3 letters.")
        saved = self.database.add_country_alias(iso2, alias, alias_type, normalized, user)
        self.invalidate()
        return saved

    def delete_alias(self, alias_id: int) -> bool:
        deleted = self.database.delete_country_alias(alias_id)
        self.invalidate()
        return deleted


def apply_country_policy(report: dict[str, Any], country: dict[str, Any] | None) -> dict[str, Any]:
    """Attach the country verdict; a HOLD hit sends an otherwise clean message to manual review."""
    if not isinstance(country, dict):
        country = None
    report["country_check"] = brief(country) if country and not country.get("error") else (
        {"error": country["error"]} if country else None)
    if not country or not country.get("hits"):
        return report
    note = f"High-risk country: {country.get('headline')}"
    report["summary"] = f"{note}. {report.get('summary', '')}".strip()
    if country.get("action") == "HOLD" and report.get("status") == "CLEAN":
        report["status"] = "BLOCKED"  # routed to the hold folder with review_state PENDING
    return report
