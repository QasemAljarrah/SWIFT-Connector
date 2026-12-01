"""SFTP relay: pull message files from one SFTP server and put them on another.

This is a separate configuration from the Secure Transfer Gateway
(config/sftp_config.json) and never reads or changes it. Files are copied
as-is (no screening). Each file is written to the destination under a
temporary ".part" name, checked for size, renamed, and only then removed from
the source (or moved to a "done" folder on the source).

    config/sftp_relay_config.json   source + destination servers and options
    data/sftp_relay_history.json    the latest transfers (newest first)
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from .config import CONFIG_DIR, DATA_DIR
from .sftp_service import SFTPClientWrapper

logger = logging.getLogger("swift.sftp_relay")

RELAY_CONFIG_PATH = CONFIG_DIR / "sftp_relay_config.json"
RELAY_HISTORY_PATH = DATA_DIR / "sftp_relay_history.json"
MASK = "••••••••"
SECRET_KEYS = ("password", "private_key", "private_key_passphrase")
SIDES = ("source", "destination")

DEFAULT_ENDPOINT: dict[str, Any] = {
    "host": "",
    "port": 22,
    "auth_mode": "password",
    "username": "",
    "password": "",
    "private_key": "",
    "private_key_passphrase": "",
    "strict_host_key": False,
    "timeout": 30,
    "folder": "/",
}

DEFAULT_RELAY_CONFIG: dict[str, Any] = {
    "enabled": False,
    "source": {**DEFAULT_ENDPOINT, "done_folder": ""},
    "destination": dict(DEFAULT_ENDPOINT),
    "file_pattern": "*.txt,*.fin,*.swift,*.mt,*.xml",
    "after_transfer": "delete",          # delete | move | keep
    "overwrite": False,
    "auto_transfer": False,
    "interval_seconds": 60,
}
AFTER_TRANSFER = ("delete", "move", "keep")


# ── Configuration ────────────────────────────────────────────────────────────

def _clean_endpoint(raw: Any, side: str) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    base = deepcopy(DEFAULT_RELAY_CONFIG[side])
    for key, default in base.items():
        if key in raw and raw[key] is not None:
            base[key] = raw[key]
    base["host"] = str(base["host"]).strip()
    base["username"] = str(base["username"]).strip()
    base["folder"] = str(base["folder"]).strip() or "/"
    if "done_folder" in base:
        base["done_folder"] = str(base["done_folder"] or "").strip()
    base["auth_mode"] = "key" if base["auth_mode"] == "key" else "password"
    base["strict_host_key"] = bool(base["strict_host_key"])
    try:
        base["port"] = min(65535, max(1, int(base["port"])))
    except (TypeError, ValueError):
        base["port"] = 22
    try:
        base["timeout"] = min(300, max(1, int(base["timeout"])))
    except (TypeError, ValueError):
        base["timeout"] = 30
    for key in SECRET_KEYS:
        base[key] = str(base.get(key) or "")
    return base


def clean_relay_config(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    config = deepcopy(DEFAULT_RELAY_CONFIG)
    config["enabled"] = bool(raw.get("enabled", config["enabled"]))
    for side in SIDES:
        config[side] = _clean_endpoint(raw.get(side), side)
    config["file_pattern"] = str(raw.get("file_pattern") or config["file_pattern"]).strip()
    after = raw.get("after_transfer", config["after_transfer"])
    config["after_transfer"] = after if after in AFTER_TRANSFER else "delete"
    config["overwrite"] = bool(raw.get("overwrite", False))
    config["auto_transfer"] = bool(raw.get("auto_transfer", False))
    try:
        config["interval_seconds"] = min(86400, max(5, int(raw.get("interval_seconds", 60))))
    except (TypeError, ValueError):
        config["interval_seconds"] = 60
    return config


def load_relay_config(path: Path | None = None) -> dict[str, Any]:
    file_path = path or RELAY_CONFIG_PATH
    try:
        return clean_relay_config(json.loads(file_path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return clean_relay_config({})
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", file_path, exc)
        return clean_relay_config({})


def merge_secrets(update: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Keep saved passwords / keys when the form sends the mask or leaves them blank."""
    merged = deepcopy(update)
    for side in SIDES:
        incoming = merged.get(side) if isinstance(merged.get(side), dict) else {}
        for key in SECRET_KEYS:
            value = incoming.get(key)
            if value is None or value in ("", MASK, "***"):
                incoming[key] = current.get(side, {}).get(key, "")
        merged[side] = incoming
    return merged


def save_relay_config(update: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    file_path = path or RELAY_CONFIG_PATH
    config = clean_relay_config(merge_secrets(update, load_relay_config(file_path)))
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temp = file_path.with_suffix(".tmp")
    temp.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, file_path)
    return config


def mask_relay_config(config: dict[str, Any]) -> dict[str, Any]:
    safe = deepcopy(config)
    for side in SIDES:
        endpoint = safe[side]
        endpoint["has_password"] = bool(endpoint.get("password"))
        endpoint["has_private_key"] = bool(endpoint.get("private_key"))
        for key in SECRET_KEYS:
            if endpoint.get(key):
                endpoint[key] = MASK
    return safe


def patterns_of(config: dict[str, Any]) -> list[str]:
    return [item.strip() for item in str(config.get("file_pattern", "")).split(",") if item.strip()] or ["*"]


def _join(folder: str, name: str) -> str:
    return f"{folder.rstrip('/')}/{name}" if folder.rstrip("/") else f"/{name}"


# ── History ─────────────────────────────────────────────────────────────────

class RelayHistory:
    def __init__(self, path: Path = RELAY_HISTORY_PATH, max_items: int = 300):
        self.path = Path(path)
        self.max_items = max_items
        self._lock = threading.Lock()

    def _read(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def add_many(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self._lock:
            items = (list(reversed(records)) + self._read())[: self.max_items]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(temp, self.path)

    def latest(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._read()[:limit]


relay_history = RelayHistory()


# ── Connection test and transfer ────────────────────────────────────────────

WrapperFactory = Callable[[dict[str, Any]], Any]


def test_endpoint(endpoint: dict[str, Any], *, wrapper_factory: WrapperFactory = SFTPClientWrapper) -> dict[str, Any]:
    """Connect to one server and check that its folder(s) exist."""
    if not endpoint.get("host"):
        return {"success": False, "message": "Enter the server address first."}
    started = time.perf_counter()
    try:
        with wrapper_factory(endpoint) as wrapper:
            folders = {"folder": endpoint.get("folder") or "/"}
            if endpoint.get("done_folder"):
                folders["done_folder"] = endpoint["done_folder"]
            status = {key: {"path": path, "exists": wrapper.dir_exists(path)} for key, path in folders.items()}
        ms = round((time.perf_counter() - started) * 1000)
        missing = [item["path"] for item in status.values() if not item["exists"]]
        message = (f"Connected in {ms} ms. Missing folder: {', '.join(missing)}" if missing
                   else f"Connected in {ms} ms. Folder found.")
        return {"success": True, "latency_ms": ms, "folders": status, "missing": missing, "message": message}
    except Exception as exc:
        logger.warning("relay_test_failed host=%s error=%s", endpoint.get("host"), type(exc).__name__)
        return {"success": False, "message": f"Could not connect to {endpoint.get('host')}: {exc}"}


def _read_bytes(wrapper: Any, path: str) -> bytes:
    with wrapper.sftp.file(path, "rb") as handle:
        return handle.read()


def _exists(wrapper: Any, path: str) -> bool:
    try:
        wrapper.sftp.stat(path)
        return True
    except (IOError, OSError):
        return False


def run_transfer(config: dict[str, Any] | None = None, *, wrapper_factory: WrapperFactory = SFTPClientWrapper,
                 history: RelayHistory | None = None) -> dict[str, Any]:
    """Copy every matching file from the source folder to the destination folder."""
    cfg = config or load_relay_config()
    history = history or relay_history
    source, destination = cfg["source"], cfg["destination"]
    run_id = uuid4().hex[:10]
    summary: dict[str, Any] = {"success": False, "run_id": run_id, "started_at": time.time(),
                               "moved": 0, "skipped": 0, "failed": 0, "items": []}
    if not source.get("host") or not destination.get("host"):
        summary["message"] = "Set both the source and the destination server first."
        return summary
    records: list[dict[str, Any]] = []
    try:
        with wrapper_factory(source) as src, wrapper_factory(destination) as dst:
            src_folder = source.get("folder") or "/"
            dst_folder = destination.get("folder") or "/"
            if not src.dir_exists(src_folder):
                summary["message"] = f"Source folder {src_folder} does not exist."
                return summary
            if not dst.ensure_dir(dst_folder):
                summary["message"] = f"Destination folder {dst_folder} does not exist and could not be created."
                return summary
            done_folder = source.get("done_folder") or ""
            if cfg["after_transfer"] == "move":
                if not done_folder:
                    summary["message"] = "Choose the source “done” folder, or change what happens after the transfer."
                    return summary
                src.ensure_dir(done_folder)
            for info in src.list_files(src_folder, patterns_of(cfg)):
                name = info["filename"]
                target = _join(dst_folder, name)
                record = {"time": time.time(), "run_id": run_id, "filename": name, "size": info.get("size", 0),
                          "source": f"{source['host']}:{info['path']}", "destination": f"{destination['host']}:{target}"}
                try:
                    if not cfg["overwrite"] and _exists(dst, target):
                        record.update(status="SKIPPED", detail="A file with this name is already at the destination.")
                        summary["skipped"] += 1
                        records.append(record)
                        continue
                    data = _read_bytes(src, info["path"])
                    temp = f"{target}.part"
                    with dst.sftp.file(temp, "wb") as handle:
                        handle.write(data)
                    written = dst.sftp.stat(temp).st_size
                    if written != len(data):
                        dst.sftp.remove(temp)
                        raise IOError(f"size check failed ({written} of {len(data)} bytes written)")
                    if _exists(dst, target):
                        dst.sftp.remove(target)
                    dst.sftp.rename(temp, target)
                    after = cfg["after_transfer"]
                    if after == "delete":
                        src.delete_file(info["path"])
                    elif after == "move":
                        moved_to = _join(done_folder, name)
                        if _exists(src, moved_to):
                            src.delete_file(moved_to)
                        src.sftp.rename(info["path"], moved_to)
                    record.update(status="MOVED" if after != "keep" else "COPIED", detail="")
                    summary["moved"] += 1
                except Exception as exc:
                    logger.warning("relay_file_failed file=%s error=%s", name, exc)
                    record.update(status="FAILED", detail=str(exc)[:300])
                    summary["failed"] += 1
                records.append(record)
        summary["success"] = summary["failed"] == 0
        total = summary["moved"] + summary["skipped"] + summary["failed"]
        summary["message"] = ("No files waiting in the source folder." if not total else
                              f"{summary['moved']} transferred, {summary['skipped']} skipped, {summary['failed']} failed.")
    except Exception as exc:
        logger.warning("relay_run_failed error=%s", exc)
        summary["message"] = f"Transfer stopped: {exc}"
    finally:
        history.add_many(records)
        summary["items"] = records
        summary["finished_at"] = time.time()
    return summary


# ── Background loop ─────────────────────────────────────────────────────────

class RelayPoller:
    """Runs the transfer every interval while the relay and its automatic transfer are on."""

    def __init__(self, loader: Callable[[], dict[str, Any]] = load_relay_config):
        self.loader = loader
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.last_result: dict[str, Any] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def sync_with(self, config: dict[str, Any]) -> None:
        if config.get("enabled") and config.get("auto_transfer"):
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        if not self.is_running:
            self._task = asyncio.create_task(self._loop())
            logger.info("SFTP relay loop started.")

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            logger.info("SFTP relay loop stopped.")
        self._task = None

    async def run_once(self) -> dict[str, Any]:
        async with self._lock:              # never two transfers at the same time
            result = await asyncio.to_thread(run_transfer, self.loader())
            self.last_result = result
            return result

    async def _loop(self) -> None:
        while True:
            interval = 60
            try:
                config = self.loader()
                interval = config.get("interval_seconds", 60)
                if config.get("enabled") and config.get("auto_transfer"):
                    await self.run_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("SFTP relay loop error: %s", exc)
            await asyncio.sleep(max(5, int(interval)))
