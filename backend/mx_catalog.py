"""Catalog of ISO 20022 (MX) message definitions and their screenable elements.

MX messages are XML. Each catalog field is identified by a short key (for
example ``Dbtr`` or ``UDbtr`` for the underlying debtor of a cover payment)
and an element *path suffix*: the chain of local element names that must end
the element's ancestry (``("UndrlygCstmrCdtTrf", "Dbtr")``). When several
definitions match the same element, the longest suffix wins, so the
underlying customer of a pacs.009 COV is never counted twice.

Field selections use the same ``"<key>:<part>"`` format as MT, e.g.
``"Cdtr:name"``. Message types are keyed by their base identifier
(``pacs.008``); every version (``pacs.008.001.08``, ``.001.10`` ...) uses the
same settings.
"""
from __future__ import annotations

from functools import lru_cache

MX_FAMILY = "MX"
MX_OTHER = "MX-Other"

# DB category ids (SMALLINT) for the MX business areas; MT uses 0-9.
MX_CATEGORY_TITLES = {
    101: "pacs · Payments clearing and settlement",
    102: "pain · Payments initiation",
    103: "camt · Cash management and investigations",
    104: "Other ISO 20022 messages",
}

MX_PARTS_BY_KIND = {
    "party": ["name", "address", "account", "full"],
    "party_noacct": ["name", "address", "full"],
    "agent": ["name", "full"],
    "text": ["full"],
}

# key -> (label, kind, path suffix, account element or None)
MX_FIELDS: dict[str, tuple[str, str, tuple[str, ...], str | None]] = {
    # Parties
    "Dbtr": ("Debtor", "party", ("Dbtr",), "DbtrAcct"),
    "Cdtr": ("Creditor", "party", ("Cdtr",), "CdtrAcct"),
    "UltmtDbtr": ("Ultimate debtor", "party_noacct", ("UltmtDbtr",), None),
    "UltmtCdtr": ("Ultimate creditor", "party_noacct", ("UltmtCdtr",), None),
    "InitgPty": ("Initiating party", "party_noacct", ("InitgPty",), None),
    "Ownr": ("Account owner", "party_noacct", ("Acct", "Ownr"), None),
    "Cretr": ("Case creator", "party_noacct", ("Cretr",), None),
    "Assgnr": ("Assigner", "agent", ("Assgnr",), None),
    "Assgne": ("Assignee", "agent", ("Assgne",), None),
    # Agents (financial institutions)
    "DbtrAgt": ("Debtor agent", "agent", ("DbtrAgt",), None),
    "CdtrAgt": ("Creditor agent", "agent", ("CdtrAgt",), None),
    "InstgAgt": ("Instructing agent", "agent", ("InstgAgt",), None),
    "InstdAgt": ("Instructed agent", "agent", ("InstdAgt",), None),
    "IntrmyAgt1": ("Intermediary agent 1", "agent", ("IntrmyAgt1",), None),
    "IntrmyAgt2": ("Intermediary agent 2", "agent", ("IntrmyAgt2",), None),
    "IntrmyAgt3": ("Intermediary agent 3", "agent", ("IntrmyAgt3",), None),
    "PrvsInstgAgt1": ("Previous instructing agent 1", "agent", ("PrvsInstgAgt1",), None),
    "PrvsInstgAgt2": ("Previous instructing agent 2", "agent", ("PrvsInstgAgt2",), None),
    "PrvsInstgAgt3": ("Previous instructing agent 3", "agent", ("PrvsInstgAgt3",), None),
    "Svcr": ("Account servicer", "agent", ("Acct", "Svcr"), None),
    # Underlying customer credit transfer (pacs.009 COV)
    "UDbtr": ("Underlying debtor", "party", ("UndrlygCstmrCdtTrf", "Dbtr"), "DbtrAcct"),
    "UCdtr": ("Underlying creditor", "party", ("UndrlygCstmrCdtTrf", "Cdtr"), "CdtrAcct"),
    "UUltmtDbtr": ("Underlying ultimate debtor", "party_noacct", ("UndrlygCstmrCdtTrf", "UltmtDbtr"), None),
    "UUltmtCdtr": ("Underlying ultimate creditor", "party_noacct", ("UndrlygCstmrCdtTrf", "UltmtCdtr"), None),
    "UDbtrAgt": ("Underlying debtor agent", "agent", ("UndrlygCstmrCdtTrf", "DbtrAgt"), None),
    "UCdtrAgt": ("Underlying creditor agent", "agent", ("UndrlygCstmrCdtTrf", "CdtrAgt"), None),
    "URmtInf": ("Underlying remittance information", "text", ("UndrlygCstmrCdtTrf", "RmtInf"), None),
    # Narrative / free text
    "RmtInf": ("Remittance information", "text", ("RmtInf",), None),
    "Purp": ("Purpose", "text", ("Purp",), None),
    "RgltryRptg": ("Regulatory reporting", "text", ("RgltryRptg",), None),
    "InstrForCdtrAgt": ("Instruction for creditor agent", "text", ("InstrForCdtrAgt",), None),
    "InstrForNxtAgt": ("Instruction for next agent", "text", ("InstrForNxtAgt",), None),
    "AddtlInf": ("Additional information", "text", ("AddtlInf",), None),
    "AddtlNtryInf": ("Additional entry information", "text", ("AddtlNtryInf",), None),
    "AddtlTxInf": ("Additional transaction information", "text", ("AddtlTxInf",), None),
}

CREDIT_TRANSFER = ["Dbtr", "Cdtr", "UltmtDbtr", "UltmtCdtr", "InitgPty", "DbtrAgt", "CdtrAgt",
                   "InstgAgt", "InstdAgt", "IntrmyAgt1", "IntrmyAgt2", "IntrmyAgt3",
                   "PrvsInstgAgt1", "PrvsInstgAgt2", "PrvsInstgAgt3",
                   "RmtInf", "Purp", "RgltryRptg", "InstrForCdtrAgt", "InstrForNxtAgt"]
FI_TRANSFER = ["Dbtr", "Cdtr", "DbtrAgt", "CdtrAgt", "InstgAgt", "InstdAgt",
               "IntrmyAgt1", "IntrmyAgt2", "IntrmyAgt3", "PrvsInstgAgt1",
               "RmtInf", "InstrForCdtrAgt", "InstrForNxtAgt"]
COVER_UNDERLYING = ["UDbtr", "UCdtr", "UUltmtDbtr", "UUltmtCdtr", "UDbtrAgt", "UCdtrAgt", "URmtInf"]
DIRECT_DEBIT = ["Cdtr", "Dbtr", "UltmtCdtr", "UltmtDbtr", "InitgPty", "CdtrAgt", "DbtrAgt",
                "InstgAgt", "InstdAgt", "RmtInf", "Purp"]
REPORTING = ["Ownr", "Svcr", "Dbtr", "Cdtr", "UltmtDbtr", "UltmtCdtr", "DbtrAgt", "CdtrAgt",
             "RmtInf", "AddtlNtryInf", "AddtlTxInf"]
INVESTIGATION = ["Assgnr", "Assgne", "Cretr", "Dbtr", "Cdtr", "UltmtDbtr", "UltmtCdtr",
                 "DbtrAgt", "CdtrAgt", "RmtInf", "AddtlInf"]

# (id, title, category, fields, label overrides, document root element)
MX_MESSAGE_DEFS: list[tuple[str, str, int, list[str], dict[str, str], str]] = [
    ("pacs.002", "FI to FI Payment Status Report", 101,
     ["InstgAgt", "InstdAgt", "Dbtr", "Cdtr", "DbtrAgt", "CdtrAgt", "AddtlInf"], {}, "FIToFIPmtStsRpt"),
    ("pacs.003", "FI to FI Customer Direct Debit", 101, DIRECT_DEBIT, {}, "FIToFICstmrDrctDbt"),
    ("pacs.004", "Payment Return", 101,
     CREDIT_TRANSFER[:13] + ["RmtInf", "AddtlInf"], {}, "PmtRtr"),
    ("pacs.008", "FI to FI Customer Credit Transfer", 101, CREDIT_TRANSFER, {}, "FIToFICstmrCdtTrf"),
    ("pacs.009", "Financial Institution Credit Transfer", 101, FI_TRANSFER,
     {"Dbtr": "Debtor institution", "Cdtr": "Creditor institution"}, "FICdtTrf"),
    ("pacs.009COV", "Financial Institution Credit Transfer (Cover)", 101, FI_TRANSFER + COVER_UNDERLYING,
     {"Dbtr": "Debtor institution", "Cdtr": "Creditor institution"}, ""),
    ("pacs.010", "Financial Institution Direct Debit", 101,
     ["Dbtr", "Cdtr", "DbtrAgt", "CdtrAgt", "InstgAgt", "InstdAgt", "RmtInf"],
     {"Dbtr": "Debtor institution", "Cdtr": "Creditor institution"}, "FIDrctDbt"),
    ("pacs.028", "FI to FI Payment Status Request", 101,
     ["InstgAgt", "InstdAgt", "Dbtr", "Cdtr", "DbtrAgt", "CdtrAgt"], {}, "FIToFIPmtStsReq"),
    ("pain.001", "Customer Credit Transfer Initiation", 102,
     ["InitgPty", "Dbtr", "UltmtDbtr", "DbtrAgt", "Cdtr", "UltmtCdtr", "CdtrAgt", "IntrmyAgt1",
      "RmtInf", "Purp", "RgltryRptg", "InstrForCdtrAgt"], {}, "CstmrCdtTrfInitn"),
    ("pain.002", "Customer Payment Status Report", 102,
     ["InitgPty", "Dbtr", "Cdtr", "DbtrAgt", "CdtrAgt", "AddtlInf"], {}, "CstmrPmtStsRpt"),
    ("pain.008", "Customer Direct Debit Initiation", 102,
     ["InitgPty", "Cdtr", "UltmtCdtr", "CdtrAgt", "Dbtr", "UltmtDbtr", "DbtrAgt", "RmtInf", "Purp"],
     {}, "CstmrDrctDbtInitn"),
    ("pain.013", "Creditor Payment Activation Request", 102,
     ["InitgPty", "Dbtr", "UltmtDbtr", "DbtrAgt", "Cdtr", "UltmtCdtr", "CdtrAgt", "RmtInf", "Purp"],
     {}, "CdtrPmtActvtnReq"),
    ("camt.029", "Resolution of Investigation", 103, INVESTIGATION, {}, "RsltnOfInvstgtn"),
    ("camt.052", "Bank to Customer Account Report", 103, REPORTING, {}, "BkToCstmrAcctRpt"),
    ("camt.053", "Bank to Customer Statement", 103, REPORTING, {}, "BkToCstmrStmt"),
    ("camt.054", "Bank to Customer Debit/Credit Notification", 103, REPORTING, {}, "BkToCstmrDbtCdtNtfctn"),
    ("camt.056", "FI to FI Payment Cancellation Request", 103, INVESTIGATION, {}, "FIToFIPmtCxlReq"),
    ("camt.057", "Notification to Receive", 103,
     ["Dbtr", "DbtrAgt", "IntrmyAgt1", "UltmtDbtr", "AddtlInf"], {}, "NtfctnToRcv"),
    ("camt.060", "Account Reporting Request", 103, ["Ownr", "Svcr"], {}, "AcctRptgReq"),
    (MX_OTHER, "Any other ISO 20022 message (generic parties)", 104,
     ["Dbtr", "Cdtr", "UltmtDbtr", "UltmtCdtr", "InitgPty", "DbtrAgt", "CdtrAgt",
      "InstgAgt", "InstdAgt", "RmtInf", "AddtlInf"], {}, ""),
]

# Document root element -> message id (used when the namespace is missing).
ROOT_ELEMENT_TO_TYPE = {root: mx for mx, _, _, _, _, root in MX_MESSAGE_DEFS if root}


# Default (mandatory) MX messages: screened out of the box on their recommended fields.
# The version is the one the bank exchanges; any version of the message is screened the same way.
MX_DEFAULT_TYPES: dict[str, str] = {
    "pacs.003": "pacs.003.001.12",
    "pacs.008": "pacs.008.001.14",
    "pacs.009": "pacs.009.001.13",
    "pacs.010": "pacs.010.001.06",
    "pain.001": "pain.001.001.13",
    "pain.008": "pain.008.001.12",
}


def recommended_fields(mx: str) -> list[str]:
    """Every party and bank name (and the party address): the "Recommended" set on the settings page."""
    keys = []
    for field in mx_message_catalog()[mx]["fields"]:
        if "name" in field["parts"]:
            keys += [f"{field['tag']}:{part}" for part in field["parts"] if part in ("name", "address")]
    return keys


def mx_default_settings() -> dict[str, dict]:
    return {mx: {"enabled": True, "fields": recommended_fields(mx), "detect_bic": False,
                 "detect_country": False, "minimum_score": None} for mx in MX_DEFAULT_TYPES}


def apply_mx_defaults(config: dict) -> tuple[dict, list[str]]:
    """Turn the default MX messages on in a configuration, keeping every choice already made:
    a type that is already screened keeps its fields; a type that is off gets the recommended fields."""
    types = dict(config.get("types") or {})
    changed = []
    for mx, default in mx_default_settings().items():
        current = types.get(mx)
        if current and current.get("enabled") and (current.get("fields") or current.get("detect_bic")
                                                   or current.get("detect_country")):
            continue
        merged = {**default, **{k: v for k, v in (current or {}).items() if k in ("detect_bic", "detect_country", "minimum_score")}}
        if current and current.get("fields"):
            merged["fields"] = current["fields"]
        types[mx] = merged
        changed.append(mx)
    return {**config, "types": types}, changed


def _build_entry(mx: str, title: str, category: int, keys: list[str], overrides: dict[str, str]) -> dict:
    fields = []
    for key in dict.fromkeys(keys):
        label, kind, path, account = MX_FIELDS[key]
        parts = MX_PARTS_BY_KIND[kind]
        fields.append({
            "tag": key,
            "label": overrides.get(key, label),
            "kind": "party" if kind.startswith("party") else kind,
            "parts": parts,
            "path": "/".join(path),
        })
    entry = {"type": mx, "title": title, "category": category, "family": MX_FAMILY, "fields": fields}
    if mx in MX_DEFAULT_TYPES:
        entry["default_version"] = MX_DEFAULT_TYPES[mx]
    return entry


@lru_cache(maxsize=1)
def mx_message_catalog() -> dict[str, dict]:
    entries = [_build_entry(mx, title, cat, keys, overrides)
               for mx, title, cat, keys, overrides, _root in MX_MESSAGE_DEFS]
    return {entry["type"]: entry for entry in entries}


@lru_cache(maxsize=1)
def _lower_index() -> dict[str, str]:
    return {key.lower(): key for key in mx_message_catalog()}


def normalize_mx_type(value: str) -> str | None:
    """Return the canonical MX id for ``pacs.008``, ``PACS.008.001.08``, ``mx-other`` ..."""
    value = (value or "").strip()
    if not value:
        return None
    lowered = value.lower()
    if lowered in _lower_index():
        return _lower_index()[lowered]
    # Strip a version suffix: pacs.008.001.08 -> pacs.008
    parts = lowered.split(".")
    if len(parts) >= 2:
        base = ".".join(parts[:2])
        if base in _lower_index():
            return _lower_index()[base]
    return None


def field_definition(key: str) -> tuple[str, str, tuple[str, ...], str | None] | None:
    return MX_FIELDS.get(key)
