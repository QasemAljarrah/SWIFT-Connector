"""Default (mandatory) MX messages: on for new installs, merged into an existing configuration safely."""
from backend.mt_catalog import normalize_type
from backend.mt_config_store import DEFAULT_MT_CONFIG
from backend.mx_catalog import MX_DEFAULT_TYPES, apply_mx_defaults, mx_message_catalog, recommended_fields


def test_the_six_default_messages_and_their_versions():
    assert MX_DEFAULT_TYPES == {"pacs.003": "pacs.003.001.12", "pacs.008": "pacs.008.001.14",
                                "pacs.009": "pacs.009.001.13", "pacs.010": "pacs.010.001.06",
                                "pain.001": "pain.001.001.13", "pain.008": "pain.008.001.12"}
    for base, version in MX_DEFAULT_TYPES.items():
        assert normalize_type(version) == base                      # that exact version is screened as this type
        assert mx_message_catalog()[base]["default_version"] == version


def test_recommended_fields_are_party_and_bank_names():
    fields = recommended_fields("pacs.008")
    assert {"Dbtr:name", "Dbtr:address", "Cdtr:name", "DbtrAgt:name"} <= set(fields)
    assert not any(key.endswith((":account", ":full")) for key in fields)


def test_new_installs_screen_the_defaults():
    assert set(MX_DEFAULT_TYPES) <= set(DEFAULT_MT_CONFIG["types"])
    assert all(DEFAULT_MT_CONFIG["types"][mx]["enabled"] for mx in MX_DEFAULT_TYPES)


def test_existing_choices_are_kept():
    config = {"minimum_score": 80, "types": {
        "MT103": {"enabled": True, "fields": ["50a:name"]},
        "pacs.008": {"enabled": True, "fields": ["Dbtr:name"], "minimum_score": 90},
        "pacs.009": {"enabled": False, "fields": ["Dbtr:name"], "detect_bic": True}}}
    merged, changed = apply_mx_defaults(config)
    assert merged["types"]["pacs.008"] == config["types"]["pacs.008"]          # already screened: untouched
    assert merged["types"]["pacs.009"]["enabled"] and merged["types"]["pacs.009"]["fields"] == ["Dbtr:name"]
    assert merged["types"]["pacs.009"]["detect_bic"] is True
    assert merged["types"]["pain.001"]["fields"] == recommended_fields("pain.001")
    assert merged["types"]["MT103"] == config["types"]["MT103"] and merged["minimum_score"] == 80
    assert set(changed) == set(MX_DEFAULT_TYPES) - {"pacs.008"}
