import json
import tempfile
from pathlib import Path
from backend.config import Settings, load_json_config


def test_load_json_config_missing_file():
    assert load_json_config("non_existent_file_xyz.json") == {}


def test_load_json_config_valid(tmp_path):
    cfg_file = tmp_path / "custom_config.json"
    cfg_file.write_text(json.dumps({"host": "0.0.0.0", "port": 9090, "reload": False}), encoding="utf-8")
    loaded = load_json_config(cfg_file)
    assert loaded["host"] == "0.0.0.0"
    assert loaded["port"] == 9090
    assert loaded["reload"] is False


def test_settings_from_flat_json(tmp_path):
    cfg_file = tmp_path / "test_flat.json"
    data = {
        "host": "192.168.1.50",
        "port": 8080,
        "reload": False,
        "workers": 4,
        "log_level": "warning"
    }
    cfg_file.write_text(json.dumps(data), encoding="utf-8")

    settings = Settings.from_env(config_path=cfg_file)
    assert settings.app_host == "192.168.1.50"
    assert settings.app_port == 8080
    assert settings.app_reload is False
    assert settings.app_workers == 4
    assert settings.app_log_level == "warning"


def test_settings_from_nested_json(tmp_path):
    cfg_file = tmp_path / "test_nested.json"
    data = {
        "hosting": {
            "host": "0.0.0.0",
            "port": 5000,
            "reload": True,
            "workers": 1,
            "log_level": "debug"
        },
        "database": {
            "host": "pgserver.internal",
            "port": 5439,
            "database": "swift_prod",
            "user": "prod_user"
        }
    }
    cfg_file.write_text(json.dumps(data), encoding="utf-8")

    settings = Settings.from_env(config_path=cfg_file)
    assert settings.app_host == "0.0.0.0"
    assert settings.app_port == 5000
    assert settings.app_reload is True
    assert settings.app_workers == 1
    assert settings.app_log_level == "debug"
    assert settings.pg_host == "pgserver.internal"
    assert settings.pg_port == 5439
    assert settings.pg_database == "swift_prod"
    assert settings.pg_user == "prod_user"


def test_settings_fallback_on_invalid_types(tmp_path):
    cfg_file = tmp_path / "test_invalid.json"
    data = {
        "port": "not-a-number",
        "workers": "invalid",
        "database": {
            "port": "bad-port"
        }
    }
    cfg_file.write_text(json.dumps(data), encoding="utf-8")

    # Should not crash, but fallback to defaults
    settings = Settings.from_env(config_path=cfg_file)
    assert settings.app_port == 8000
    assert settings.app_workers == 1
    assert settings.pg_port == 5432
