"""JSON backup storage for the MT screening selections.

PostgreSQL is the primary store (see DatabaseStore.load_mt_settings /
save_mt_settings). This file keeps a local copy so the screening page still
works when the database is unreachable. Older files in the flat
{message_types, selected_fields} format are migrated automatically.
"""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .schemas import MTConfigurationUpdate


from .mx_catalog import mx_default_settings

# New installations: MT103 plus the default (mandatory) MX messages.
DEFAULT_MT_CONFIG = {"minimum_score": 85, "types": {"MT103": {"enabled": True, "fields": ["50a:name", "59a:name"]},
                                                     **mx_default_settings()}}


def with_summary(config: dict) -> dict:
    """Add the derived list of enabled message types used by the screening page."""
    types = config.get("types", {})
    enabled = [mt for mt, setting in types.items() if setting.get("enabled") and
               (setting.get("fields") or setting.get("detect_bic") or setting.get("detect_country"))]
    return {"minimum_score": config.get("minimum_score", 85), "types": types, "message_types": enabled}


def load_mt_config(path: Path) -> dict:
    if not path.exists():
        save_mt_config(path, DEFAULT_MT_CONFIG)
        return MTConfigurationUpdate.model_validate(DEFAULT_MT_CONFIG).model_dump()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return MTConfigurationUpdate.model_validate(loaded).model_dump()
    except (OSError, ValueError):
        return MTConfigurationUpdate.model_validate(DEFAULT_MT_CONFIG).model_dump()


def save_mt_config(path: Path, config: dict) -> None:
    validated = MTConfigurationUpdate.model_validate(config).model_dump()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as temp_file:
            temp_path = Path(temp_file.name)
            json.dump(validated, temp_file, indent=2)
            temp_file.write("\n")
        os.replace(temp_path, path)
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()
