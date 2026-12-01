"""The gateway health check must reflect a real connection, not just the poller flag."""
import time
from unittest.mock import patch

from backend import sftp_service
from backend.sftp_service import SFTPBackgroundPoller, friendly_sftp_error, sftp_health

CONFIG = {"enabled": True, "host": "sftp.bank.local", "port": 22, "username": "swift",
          "auto_poll": True, "poll_interval_seconds": 30, "timeout": 30}


class FakePoller:
    def __init__(self, running=True, **extra):
        self.is_running = running
        self.last_sync_time = extra.get("last_sync_time")
        self.last_success_time = extra.get("last_success_time", time.time())
        self.last_error = extra.get("last_error")
        self.consecutive_failures = extra.get("consecutive_failures", 0)


def connected(dirs=None):
    dirs = dirs or {"input_dir": {"path": "/var/swift/1_CORE_TO_SWIFT", "exists": True}}
    return {"success": True, "message": "ok", "directories": dirs}


def test_poller_running_but_server_down_is_not_healthy():
    failure = {"success": False, "message": "Network/Connection error: timed out", "directories": {}}
    with patch.object(sftp_service, "check_sftp_connection", return_value=failure):
        result = sftp_health(CONFIG, FakePoller(running=True))
    assert result["state"] == "bad"
    assert result["connected"] is False
    assert "No answer from sftp.bank.local:22" in result["detail"]


def test_connected_and_polling_is_healthy():
    with patch.object(sftp_service, "check_sftp_connection", return_value=connected()):
        result = sftp_health(CONFIG, FakePoller())
    assert result["state"] == "ok"
    assert result["value"] == "Connected · polling every 30s"


def test_health_probe_uses_short_timeout():
    with patch.object(sftp_service, "check_sftp_connection", return_value=connected()) as probe:
        sftp_health(CONFIG, FakePoller())
    assert probe.call_args.args[0]["timeout"] <= sftp_service.HEALTH_CONNECT_TIMEOUT


def test_missing_inbox_folder_is_a_problem():
    dirs = {"input_dir": {"path": "/in", "exists": False}}
    with patch.object(sftp_service, "check_sftp_connection", return_value=connected(dirs)):
        result = sftp_health(CONFIG, FakePoller())
    assert result["state"] == "bad"
    assert "/in" in result["detail"]


def test_failing_polls_and_stale_polls_warn():
    with patch.object(sftp_service, "check_sftp_connection", return_value=connected()):
        failing = sftp_health(CONFIG, FakePoller(consecutive_failures=3, last_error="boom"))
        stale = sftp_health(CONFIG, FakePoller(last_success_time=time.time() - 3600))
        stopped = sftp_health(CONFIG, FakePoller(running=False))
    assert failing["state"] == "warn" and "3 poll(s) failed" in failing["detail"]
    assert stale["state"] == "warn" and "No successful poll" in stale["detail"]
    assert stopped["state"] == "warn" and "not running" in stopped["detail"]


def test_disabled_and_unconfigured():
    assert sftp_health({**CONFIG, "enabled": False}, FakePoller())["state"] == "off"
    assert sftp_health({**CONFIG, "host": ""}, FakePoller())["state"] == "bad"


def test_friendly_errors():
    assert "Login refused" in friendly_sftp_error("Authentication failed: bad", CONFIG)
    assert "refused" in friendly_sftp_error("[WinError 10061] actively refused", CONFIG)
    assert "could not be found" in friendly_sftp_error("[Errno 11001] getaddrinfo failed", CONFIG)


def test_poller_records_sync_outcomes():
    poller = SFTPBackgroundPoller(app_state=None)
    poller.record_sync({"success": False, "message": "down"})
    poller.record_sync({"success": False, "message": "down"})
    assert poller.consecutive_failures == 2 and poller.last_error == "down"
    poller.record_sync({"success": True})
    assert poller.consecutive_failures == 0 and poller.last_success_time
