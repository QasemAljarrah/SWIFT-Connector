"""SFTP relay (source -> destination): config handling and the transfer loop, with in-memory servers."""
from __future__ import annotations

import stat as stat_mod
from types import SimpleNamespace

from backend import sftp_relay
from backend.sftp_relay import (MASK, RelayHistory, clean_relay_config, load_relay_config, mask_relay_config,
                                run_transfer, save_relay_config)


class FakeServer:
    """A tiny in-memory SFTP server: {path: bytes} plus a set of folders."""
    def __init__(self, folders, files=None):
        self.folders = set(folders)
        self.files = dict(files or {})


class FakeSFTP:
    def __init__(self, server):
        self.s = server

    def stat(self, path):
        if path in self.s.files:
            return SimpleNamespace(st_size=len(self.s.files[path]), st_mode=stat_mod.S_IFREG)
        if path in self.s.folders:
            return SimpleNamespace(st_size=0, st_mode=stat_mod.S_IFDIR)
        raise IOError(path)

    def file(self, path, mode):
        server = self.s

        class Handle:
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def read(self): return server.files[path]
            def write(self, data): server.files[path] = bytes(data)
        return Handle()

    def remove(self, path): del self.s.files[path]

    def rename(self, old, new): self.s.files[new] = self.s.files.pop(old)


class FakeWrapper:
    def __init__(self, server):
        self.server = server
        self.sftp = FakeSFTP(server)

    def __enter__(self): return self
    def __exit__(self, *exc): return False

    def dir_exists(self, path): return path in self.server.folders

    def ensure_dir(self, path):
        self.server.folders.add(path)
        return True

    def list_files(self, folder, patterns):
        import fnmatch
        out = []
        for path, data in sorted(self.server.files.items()):
            parent, name = path.rsplit("/", 1)
            if parent == folder.rstrip("/") and any(fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns):
                out.append({"filename": name, "size": len(data), "path": path})
        return out

    def delete_file(self, path): del self.server.files[path]


def make(tmp_path, after="delete", overwrite=False, **source_extra):
    src = FakeServer({"/out", "/out/DONE"}, {"/out/a.fin": b"{1:F01}A", "/out/b.xml": b"<x/>", "/out/skip.log": b"no"})
    dst = FakeServer({"/in"})
    servers = {"src.local": src, "dst.local": dst}
    config = clean_relay_config({
        "enabled": True, "file_pattern": "*.fin,*.xml", "after_transfer": after, "overwrite": overwrite,
        "source": {"host": "src.local", "folder": "/out", **source_extra},
        "destination": {"host": "dst.local", "folder": "/in"},
    })
    history = RelayHistory(tmp_path / "history.json")
    factory = lambda endpoint: FakeWrapper(servers[endpoint["host"]])
    return src, dst, config, history, factory


def test_transfer_moves_matching_files_and_deletes_source(tmp_path):
    src, dst, config, history, factory = make(tmp_path)
    result = run_transfer(config, wrapper_factory=factory, history=history)
    assert result["success"] and result["moved"] == 2
    assert dst.files == {"/in/a.fin": b"{1:F01}A", "/in/b.xml": b"<x/>"}
    assert set(src.files) == {"/out/skip.log"}
    assert [item["status"] for item in history.latest()] == ["MOVED", "MOVED"]


def test_existing_destination_file_is_skipped_unless_overwrite(tmp_path):
    src, dst, config, history, factory = make(tmp_path)
    dst.files["/in/a.fin"] = b"old"
    result = run_transfer(config, wrapper_factory=factory, history=history)
    assert result["skipped"] == 1 and dst.files["/in/a.fin"] == b"old" and "/out/a.fin" in src.files

    src, dst, config, history, factory = make(tmp_path, overwrite=True)
    dst.files["/in/a.fin"] = b"old"
    run_transfer(config, wrapper_factory=factory, history=history)
    assert dst.files["/in/a.fin"] == b"{1:F01}A"


def test_move_to_done_folder_and_keep(tmp_path):
    src, dst, config, history, factory = make(tmp_path, after="move", done_folder="/out/DONE")
    run_transfer(config, wrapper_factory=factory, history=history)
    assert "/out/DONE/a.fin" in src.files and "/out/a.fin" not in src.files

    src, dst, config, history, factory = make(tmp_path, after="keep")
    result = run_transfer(config, wrapper_factory=factory, history=history)
    assert result["moved"] == 2 and "/out/a.fin" in src.files and "/in/a.fin" in dst.files


def test_missing_servers_or_done_folder_stop_early(tmp_path):
    result = run_transfer(clean_relay_config({}), history=RelayHistory(tmp_path / "h.json"))
    assert not result["success"] and "source and the destination" in result["message"]
    src, dst, config, history, factory = make(tmp_path, after="move")
    result = run_transfer(config, wrapper_factory=factory, history=history)
    assert not result["success"] and dst.files == {}


def test_secrets_are_kept_masked_and_separate_from_gateway(tmp_path):
    path = tmp_path / "relay.json"
    save_relay_config({"source": {"host": "a", "password": "s3cret"}, "destination": {"host": "b"}}, path)
    save_relay_config({"source": {"host": "a2", "password": MASK}, "destination": {"host": "b"}}, path)
    saved = load_relay_config(path)
    assert saved["source"]["host"] == "a2" and saved["source"]["password"] == "s3cret"
    masked = mask_relay_config(saved)
    assert masked["source"]["password"] == MASK and masked["source"]["has_password"]
    assert sftp_relay.RELAY_CONFIG_PATH.name == "sftp_relay_config.json"


def test_clean_config_bounds_values():
    config = clean_relay_config({"after_transfer": "explode", "interval_seconds": 1, "source": {"port": 99999}})
    assert config["after_transfer"] == "delete" and config["interval_seconds"] == 5 and config["source"]["port"] == 65535
