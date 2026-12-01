"""Two-server Secure Transfer Gateway: core banking and SWIFT on different SFTP servers.

Every message is screened before it is delivered to the other server. Uses an
in-memory SFTP server behind the real SFTPClientWrapper file operations, so the
safe delivery (.part, size check, rename) is exercised for real.
"""
from __future__ import annotations

import asyncio
import io
import stat as stat_module
from types import SimpleNamespace

import pytest

from backend import sftp_service
from backend.sftp_service import (
    SFTPClientWrapper, SFTPHistoryTracker, clean_swift_server, load_sftp_config, mask_sftp_config,
    route_held_record, save_sftp_config, sftp_health, sync_sftp_inbox, two_server_mode,
)

OUTGOING = "{1:F01BANKJOAXAXXX0000000000}{2:I103BANKDEFFXXXXN}{4:\n:20:REF-OUT\n:59:/1\nJOHN SMITH\n-}"
INCOMING = "{1:F01BANKJOAXAXXX0000000000}{2:O1031200250101BANKDEFFAXXX00000000002501011200N}{4:\n:20:REF-IN\n-}"


# ── In-memory SFTP server ─────────────────────────────────────────────────────

class MemorySFTP:
    """Just enough of paramiko.SFTPClient for the gateway."""

    def __init__(self, name: str):
        self.name = name
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = {"/"}
        self.truncate_next_write = False

    def _parent(self, path: str) -> str:
        return path.rsplit("/", 1)[0] or "/"

    def stat(self, path: str):
        path = path.rstrip("/") or "/"
        if path in self.dirs:
            return SimpleNamespace(st_mode=stat_module.S_IFDIR, st_size=0, st_mtime=0)
        if path in self.files:
            return SimpleNamespace(st_mode=stat_module.S_IFREG, st_size=len(self.files[path]), st_mtime=0)
        raise IOError(f"No such file: {path}")

    def mkdir(self, path: str):
        if self._parent(path) not in self.dirs:
            raise IOError(f"No parent for {path}")
        self.dirs.add(path.rstrip("/"))

    def listdir_attr(self, folder: str):
        folder = folder.rstrip("/")
        return [SimpleNamespace(filename=path.rsplit("/", 1)[1], st_mode=stat_module.S_IFREG,
                                st_size=len(data), st_mtime=0)
                for path, data in sorted(self.files.items()) if self._parent(path) == folder]

    def file(self, path: str, mode: str):
        sftp = self
        if "w" in mode:
            if self._parent(path) not in self.dirs:
                raise IOError(f"No folder for {path}")

            class Writer(io.BytesIO):
                def __exit__(self, *exc):
                    data = self.getvalue()
                    if sftp.truncate_next_write:
                        sftp.truncate_next_write = False
                        data = data[: len(data) // 2]
                    sftp.files[path] = data
                    return super().__exit__(*exc)
            return Writer()
        if path not in self.files:
            raise IOError(f"No such file: {path}")
        return io.BytesIO(self.files[path])

    def remove(self, path: str):
        if path not in self.files:
            raise IOError(f"No such file: {path}")
        del self.files[path]

    def rename(self, old: str, new: str):
        if new in self.files:
            raise IOError("Target exists")
        self.files[new] = self.files.pop(old)

    def posix_rename(self, old: str, new: str):
        self.files[new] = self.files.pop(old)

    def close(self):
        pass

    def put(self, path: str, text: str):
        folder = self._parent(path)
        parts = folder.strip("/").split("/")
        for i in range(1, len(parts) + 1):
            self.dirs.add("/" + "/".join(parts[:i]))
        self.files[path] = text.encode()

    def text(self, path: str) -> str:
        return self.files[path].decode()


@pytest.fixture
def servers(monkeypatch, tmp_path):
    hosts = {"core.bank": MemorySFTP("core"), "swift.bank": MemorySFTP("swift")}
    down: set[str] = set()

    class MemoryWrapper(SFTPClientWrapper):
        def connect(self):
            host = self.config.get("host")
            if host in down or host not in hosts:
                raise OSError(f"[Errno 10061] Connection refused ({host})")
            self.sftp = hosts[host]
            return self.sftp

    monkeypatch.setattr(sftp_service, "SFTPClientWrapper", MemoryWrapper)
    monkeypatch.setattr(sftp_service, "DEFAULT_SFTP_CONFIG_PATH", tmp_path / "sftp_config.json")
    tracker = SFTPHistoryTracker(tmp_path / "sftp_history.json")
    monkeypatch.setattr(sftp_service, "history_tracker", tracker)

    async def fake_screen(raw, message_type, app_state, mode):
        if "HIT" in raw:
            return {"status": "BLOCKED", "summary": "possible match", "detections_count": 1}
        return {"status": "CLEAN", "summary": "no match", "detections_count": 0}
    monkeypatch.setattr(sftp_service, "screen_message_backend", fake_screen)
    return SimpleNamespace(core=hosts["core.bank"], swift=hosts["swift.bank"], down=down, tracker=tracker)


def two_server_config(**swift_overrides):
    config = load_sftp_config()
    config.update({
        "host": "core.bank", "username": "core-user", "password": "core-pass",
        "swift_root_dir": "/core", "input_dir": "/core/1_CORE_TO_SWIFT", "clean_to_core_dir": "/core/3_CLEARED_TO_CORE",
        "blocked_dir": "/core/5_REJECTED", "error_dir": "/core/6_ERRORS", "archive_dir": "/core/7_ARCHIVE",
        "transfer_copy_dir": "/core/8_TRANSFERRED",
        "swift_to_core_dir": "/swift/2_SWIFT_TO_CORE", "clean_to_swift_dir": "/swift/3_CLEARED_TO_SWIFT",
        "delete_after_processing": True,
    })
    config["swift_server"] = clean_swift_server({"enabled": True, "host": "swift.bank", "username": "swift-user",
                                                 "password": "swift-pass", "hold_dir": "/swift/4_ON_HOLD",
                                                 **swift_overrides})
    return config


def sync(config):
    # As an operator would: "Verify & create folders" first, then the sync.
    assert sftp_service.ensure_remote_directories(config)["success"]
    return asyncio.run(sync_sftp_inbox(SimpleNamespace(), config))


# ── Routing ───────────────────────────────────────────────────────────────────

def test_outgoing_message_is_screened_then_delivered_to_the_swift_server(servers):
    servers.core.put("/core/1_CORE_TO_SWIFT/pay1.fin", OUTGOING)
    result = sync(two_server_config())

    assert result["success"] and result["clean_count"] == 1, result
    assert servers.swift.text("/swift/3_CLEARED_TO_SWIFT/pay1.fin") == OUTGOING
    assert "/core/1_CORE_TO_SWIFT/pay1.fin" not in servers.core.files          # taken from the core inbox
    assert servers.core.text("/core/8_TRANSFERRED/pay1.fin") == OUTGOING      # copy of the transfer, on core
    assert servers.core.text("/core/7_ARCHIVE/pay1.fin") == OUTGOING          # archive on core
    assert not [p for p in servers.swift.files if p.endswith(".part")]        # no half-written files left
    assert "/core/3_CLEARED_TO_SWIFT/pay1.fin" not in servers.core.files      # nothing cleared on the wrong server
    record = servers.tracker.get_records()[0]
    assert record["source_server"] == "core" and record["dest_server"] == "swift"
    assert record["transfer_copy_path"] == "/core/8_TRANSFERRED/pay1.fin"


def test_incoming_message_is_screened_then_delivered_to_the_core_server(servers):
    servers.swift.put("/swift/2_SWIFT_TO_CORE/in1.fin", INCOMING)
    result = sync(two_server_config())

    assert result["clean_count"] == 1, result
    assert servers.core.text("/core/3_CLEARED_TO_CORE/in1.fin") == INCOMING
    assert "/swift/2_SWIFT_TO_CORE/in1.fin" not in servers.swift.files
    assert servers.core.text("/core/8_TRANSFERRED/in1.fin") == INCOMING
    record = servers.tracker.get_records()[0]
    assert record["source_server"] == "swift" and record["dest_server"] == "core"


def test_held_messages_wait_on_the_server_they_came_from(servers):
    servers.core.put("/core/1_CORE_TO_SWIFT/out-hit.fin", OUTGOING.replace("REF-OUT", "HIT"))
    servers.swift.put("/swift/2_SWIFT_TO_CORE/in-hit.fin", INCOMING.replace("REF-IN", "HIT"))
    result = sync(two_server_config())

    assert result["pending_count"] == 2, result
    assert "/core/4_ON_HOLD/out-hit.fin" in servers.core.files
    assert "/swift/4_ON_HOLD/in-hit.fin" in servers.swift.files
    assert not [p for p in servers.swift.files if "CLEARED" in p] and not [p for p in servers.core.files if "CLEARED" in p]
    assert not [p for p in servers.core.files if "8_TRANSFERRED" in p]        # nothing crossed yet
    held = {r["filename"]: r for r in servers.tracker.pending_reviews()}
    assert held["out-hit.fin"]["hold_server"] == "core" and held["in-hit.fin"]["hold_server"] == "swift"


def test_releasing_a_held_incoming_message_delivers_it_to_core(servers):
    config = two_server_config()
    servers.swift.put("/swift/2_SWIFT_TO_CORE/in-hit.fin", INCOMING.replace("REF-IN", "HIT"))
    sync(config)
    record = servers.tracker.pending_reviews()[0]

    updated = route_held_record(record["id"], "release", "officer", config=config, tracker=servers.tracker)

    assert servers.core.text("/core/3_CLEARED_TO_CORE/in-hit.fin").endswith("-}")
    assert "/swift/4_ON_HOLD/in-hit.fin" not in servers.swift.files
    assert "/core/8_TRANSFERRED/in-hit.fin" in servers.core.files
    assert updated["status"] == "CLEAN" and updated["dest_server"] == "core"


def test_blocking_a_held_outgoing_message_rejects_it_on_core(servers):
    config = two_server_config()
    servers.core.put("/core/1_CORE_TO_SWIFT/out-hit.fin", OUTGOING.replace("REF-OUT", "HIT"))
    sync(config)
    record = servers.tracker.pending_reviews()[0]

    route_held_record(record["id"], "block", "officer", config=config, tracker=servers.tracker)

    assert "/core/5_REJECTED/out-hit.fin" in servers.core.files
    assert "/core/4_ON_HOLD/out-hit.fin" not in servers.core.files
    assert not [p for p in servers.swift.files if p.endswith("out-hit.fin")]  # never reaches SWIFT


def test_nothing_moves_when_the_swift_server_is_unreachable(servers):
    servers.down.add("swift.bank")
    servers.core.put("/core/1_CORE_TO_SWIFT/pay1.fin", OUTGOING)
    result = asyncio.run(sync_sftp_inbox(SimpleNamespace(), two_server_config()))

    assert result["success"] is False
    assert "SWIFT SFTP server connection failed" in result["message"]
    assert "/core/1_CORE_TO_SWIFT/pay1.fin" in servers.core.files            # still waiting, retried next poll
    assert servers.tracker.get_records() == []


def test_incomplete_upload_is_never_given_its_final_name(servers):
    servers.swift.put("/swift/3_CLEARED_TO_SWIFT/.keep", "")
    wrapper = sftp_service.SFTPClientWrapper({"host": "swift.bank"})
    wrapper.connect()
    servers.swift.truncate_next_write = True
    with pytest.raises(IOError, match="Incomplete upload"):
        wrapper.write_text_file_atomic("/swift/3_CLEARED_TO_SWIFT/pay1.fin", OUTGOING)
    assert "/swift/3_CLEARED_TO_SWIFT/pay1.fin" not in servers.swift.files
    assert "/swift/3_CLEARED_TO_SWIFT/pay1.fin.part" not in servers.swift.files


def test_one_server_setup_is_unchanged(servers):
    config = two_server_config(enabled=False)
    config["swift_to_core_dir"] = "/core/2_SWIFT_TO_CORE"
    config["clean_to_swift_dir"] = "/core/3_CLEARED_TO_SWIFT"
    assert not two_server_mode(config)
    servers.core.put("/core/1_CORE_TO_SWIFT/pay1.fin", OUTGOING)
    sync(config)

    assert servers.core.text("/core/3_CLEARED_TO_SWIFT/pay1.fin") == OUTGOING
    assert not servers.swift.files                                            # the second server is never used
    assert "/core/8_TRANSFERRED/pay1.fin" not in servers.core.files
    assert "source_server" not in servers.tracker.get_records()[0]


# ── Settings, health and folders ──────────────────────────────────────────────

def test_swift_server_secrets_are_kept_and_masked(servers):
    save_sftp_config(two_server_config())
    save_sftp_config({"swift_server": {"enabled": True, "host": "swift.bank", "username": "swift-user",
                                       "password": "••••••••", "hold_dir": "/swift/4_ON_HOLD"}})
    saved = load_sftp_config()
    assert saved["swift_server"]["password"] == "swift-pass"                  # the mask did not overwrite it
    masked = mask_sftp_config(saved)
    assert masked["swift_server"]["password"] == "••••••••" and masked["swift_server"]["has_password"]
    assert masked["password"] == "••••••••" and masked["two_server_mode"] is True
    assert "swift-pass" not in str(masked) and "core-pass" not in str(masked)


def test_health_names_the_server_that_is_down(servers):
    config = two_server_config()
    for path in ("/core/1_CORE_TO_SWIFT/.keep", "/swift/2_SWIFT_TO_CORE/.keep"):
        (servers.core if path.startswith("/core") else servers.swift).put(path, "")
    servers.down.add("swift.bank")
    health = sftp_health(config)
    assert health["state"] == "bad" and health["detail"].startswith("SWIFT server:")

    servers.down.clear()
    sftp_service.ensure_remote_directories(config)
    health = sftp_health(config)
    assert health["connected"] is True and health["state"] != "bad", health
    assert health["swift_host"] == "swift.bank" and health["missing_dirs"] == []


def test_verify_and_create_folders_creates_each_folder_on_its_own_server(servers):
    result = sftp_service.ensure_remote_directories(two_server_config())
    assert result["success"], result
    assert {"/swift/2_SWIFT_TO_CORE", "/swift/3_CLEARED_TO_SWIFT", "/swift/4_ON_HOLD"} <= servers.swift.dirs
    assert {"/core/1_CORE_TO_SWIFT", "/core/3_CLEARED_TO_CORE", "/core/4_ON_HOLD", "/core/5_REJECTED",
            "/core/8_TRANSFERRED"} <= servers.core.dirs
    assert "/core/3_CLEARED_TO_SWIFT" not in servers.core.dirs


def test_api_rejects_an_enabled_swift_server_without_host():
    from backend.schemas import SFTPConfigUpdate
    with pytest.raises(ValueError, match="SWIFT server host"):
        SFTPConfigUpdate(host="core.bank", username="u", input_dir="/a", blocked_dir="/b",
                         swift_server={"enabled": True, "host": "", "username": ""})
