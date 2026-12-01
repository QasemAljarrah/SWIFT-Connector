"""Parser for ISO 20022 (MX) XML messages.

Accepts a bare ``<Document>``, a Business Application Header plus Document
(with or without a wrapping element, e.g. an Alliance ``DataPDU``), and files
with an XML declaration or BOM. Element matching uses local names only, so
any namespace prefix or version works.

Security: DTDs and entity declarations are rejected before parsing, so no
external entity or entity-expansion payload ever reaches the XML parser.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from .mx_catalog import (MX_FIELDS, MX_OTHER, ROOT_ELEMENT_TO_TYPE, mx_message_catalog,
                         normalize_mx_type)

MX_ID_RE = re.compile(r"\b(pacs|pain|camt|head|admi|acmt|reda|remt|auth|sese|semt|setr|colr|trea|caaa|catm|tsmt|tsin)\.(\d{3})\.\d{3}\.\d{2}\b", re.I)
XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>", re.I)
SKIP_NAME_SUBTREES = {"PstlAdr", "CtctDtls", "SchmeNm", "Id"}
ADDRESS_ORDER = ["Dept", "SubDept", "StrtNm", "BldgNb", "BldgNm", "Flr", "PstBx", "Room",
                 "PstCd", "TwnNm", "TwnLctnNm", "DstrctNm", "CtrySubDvsn", "Ctry"]


class MXParseError(ValueError):
    pass


def looks_like_mx(text: str) -> bool:
    stripped = (text or "").lstrip("﻿ \t\r\n")
    return stripped.startswith("<")


def local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].split(":")[-1]


def parse_xml(text: str) -> ET.Element:
    """Parse the message safely and return the root element."""
    body = (text or "").lstrip("﻿")
    if re.search(r"<!DOCTYPE|<!ENTITY", body, re.I):
        raise MXParseError("XML messages with a DOCTYPE or ENTITY declaration are not accepted.")
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        # A BAH and Document side by side have two roots; wrap them.
        inner = XML_DECL_RE.sub("", body, count=1)
        try:
            return ET.fromstring(f"<MxEnvelope>{inner}</MxEnvelope>")
        except ET.ParseError as exc:
            raise MXParseError(f"The XML message could not be parsed ({exc}).") from exc


def _find_local(root: ET.Element, name: str) -> ET.Element | None:
    for element in root.iter():
        if local(element.tag) == name:
            return element
    return None


def _text(element: ET.Element | None) -> str:
    return (element.text or "").strip() if element is not None and element.text else ""


def _child(element: ET.Element | None, *names: str) -> ET.Element | None:
    """Follow a chain of direct-child local names."""
    current = element
    for name in names:
        if current is None:
            return None
        current = next((child for child in current if local(child.tag) == name), None)
    return current


def document_element(root: ET.Element) -> ET.Element:
    if local(root.tag) == "Document":
        return root
    found = _find_local(root, "Document")
    return found if found is not None else root


def app_header(root: ET.Element) -> ET.Element | None:
    return root if local(root.tag) == "AppHdr" else _find_local(root, "AppHdr")


def full_message_id(root: ET.Element) -> str | None:
    """Return e.g. ``pacs.008.001.08`` from the BAH or the Document namespace."""
    header = app_header(root)
    definition = _text(_child(header, "MsgDefIdr")) if header is not None else ""
    if definition and MX_ID_RE.search(definition):
        return MX_ID_RE.search(definition).group(0).lower()
    document = document_element(root)
    for candidate in (document.tag, *(child.tag for child in document)):
        match = MX_ID_RE.search(str(candidate))
        if match:
            return match.group(0).lower()
    return None


def detect_mx_type(text_or_root: str | ET.Element) -> str:
    """Return the configured MX id (``pacs.008``, ``pacs.009COV``, ``MX-Other``) or ``UNKNOWN``."""
    try:
        root = parse_xml(text_or_root) if isinstance(text_or_root, str) else text_or_root
    except MXParseError:
        return "UNKNOWN"
    full_id = full_message_id(root)
    document = document_element(root)
    business_root = next(iter(document), None) if local(document.tag) == "Document" else None
    mx = normalize_mx_type(full_id) if full_id else None
    if not mx and business_root is not None:
        mx = ROOT_ELEMENT_TO_TYPE.get(local(business_root.tag))
    if not mx:
        if full_id or business_root is not None:
            return MX_OTHER
        return "UNKNOWN"
    if mx == "pacs.009":
        header = app_header(root)
        service = _text(_child(header, "BizSvc")) if header is not None else ""
        if _find_local(document, "UndrlygCstmrCdtTrf") is not None or ".cov" in service.lower():
            return "pacs.009COV"
    return mx


# ── Element matching ──────────────────────────────────────────────────────────

def _ancestry(document: ET.Element) -> list[tuple[ET.Element, tuple[str, ...]]]:
    """Every element below the Document with its tuple of ancestor local names."""
    result: list[tuple[ET.Element, tuple[str, ...]]] = []

    def walk(element: ET.Element, path: tuple[str, ...]) -> None:
        for child in element:
            child_path = path + (local(child.tag),)
            result.append((child, child_path))
            walk(child, child_path)

    walk(document, ())
    return result


def _matching_key(path: tuple[str, ...], keys: list[str]) -> str | None:
    """Longest path-suffix match among the given field keys."""
    best, best_len = None, 0
    for key in keys:
        suffix = MX_FIELDS[key][2]
        if len(suffix) > best_len and path[-len(suffix):] == suffix:
            best, best_len = key, len(suffix)
    return best


def _first_name(element: ET.Element) -> str:
    """Nearest <Nm> below a party/agent, ignoring contact and address subtrees."""
    queue = [element]
    while queue:
        nxt = []
        for node in queue:
            for child in node:
                name = local(child.tag)
                if name == "Nm" and _text(child):
                    return _text(child)
                if name not in SKIP_NAME_SUBTREES:
                    nxt.append(child)
        queue = nxt
    return ""


def _address(element: ET.Element) -> tuple[str, str]:
    """Return (address text, country) from the nearest PstlAdr."""
    postal = _find_local(element, "PstlAdr")
    country = ""
    if postal is None:
        residence = _find_local(element, "CtryOfRes")
        return "", _text(residence)
    lines = [_text(line) for line in postal if local(line.tag) == "AdrLine" and _text(line)]
    structured = []
    for name in ADDRESS_ORDER:
        value = _text(_child(postal, name))
        if value:
            structured.append(value)
            if name == "Ctry":
                country = value
    if not country:
        country = _text(_find_local(element, "CtryOfRes"))
    return "\n".join(lines + [part for part in structured if part not in lines]), country


def _bic(element: ET.Element | None) -> str:
    if element is None:
        return ""
    for name in ("BICFI", "AnyBIC", "BIC", "BICOrBEI"):
        found = _find_local(element, name)
        if found is not None and _text(found):
            return _text(found).upper()
    return ""


def _account(container: ET.Element | None, account_element: str | None) -> str:
    if container is None or not account_element:
        return ""
    account = _child(container, account_element)
    if account is None:
        return ""
    iban = _find_local(account, "IBAN")
    if iban is not None and _text(iban):
        return _text(iban)
    other = _child(account, "Id", "Othr", "Id")
    return _text(other)


def _full_text(element: ET.Element) -> str:
    values = [text.strip() for text in element.itertext() if text and text.strip()]
    return "\n".join(values)


def _parent_map(document: ET.Element) -> dict[ET.Element, ET.Element]:
    return {child: parent for parent in document.iter() for child in parent}


def mx_occurrences(text: str, message_type: str | None = None) -> list[dict[str, Any]]:
    """Return one entry per matched catalog element with its parsed parts."""
    root = parse_xml(text)
    document = document_element(root)
    mx = message_type or detect_mx_type(root)
    entry = mx_message_catalog().get(mx) or mx_message_catalog()[MX_OTHER]
    keys = [field["tag"] for field in entry["fields"]]
    parents = _parent_map(document)
    occurrences = []
    for element, path in _ancestry(document):
        key = _matching_key(path, keys)
        if not key:
            continue
        # Skip nested repeats (e.g. Dbtr/Pty inside an outer Dbtr already matched).
        if any(_matching_key(path[:i], keys) == key for i in range(1, len(path))):
            continue
        label, kind, _suffix, account_element = MX_FIELDS[key]
        full = _full_text(element)
        if not full:
            continue
        parts: dict[str, str] = {}
        country = ""
        bic = ""
        if kind != "text":
            name = _first_name(element)
            address, country = _address(element)
            bic = _bic(element)
            account = _account(parents.get(element), account_element)
            if name:
                parts["name"] = name
            if address:
                parts["address"] = address
            if account:
                parts["account"] = account
        occurrences.append({"tag": key, "label": label, "kind": kind, "path": "/".join(path),
                            "value": full, "parts": parts, "country": country, "bic": bic})
    return occurrences


def extract_mx_persisted_fields(text: str, limit: int = 1000) -> list[dict[str, Any]]:
    """Every leaf value under the Document, in order, tagged with its short path."""
    root = parse_xml(text)
    document = document_element(root)
    fields = []
    for element, path in _ancestry(document):
        if len(element) or not _text(element):
            continue
        tag = "/".join(path[-2:])
        fields.append({"sequence": len(fields) + 1, "tag": tag[:20], "option": None,
                       "original_value": _text(element), "path": "/".join(path)})
        if len(fields) >= limit:
            break
    return fields


def extract_mx_screening_fields(text: str, message_type: str,
                                type_config: dict[str, Any] | None) -> list[dict[str, Any]]:
    configured = (type_config or {}).get("fields") or []
    if not configured:
        return []
    occurrences = mx_occurrences(text, message_type)
    results = []
    for key in configured:
        tag, _, part = key.partition(":")
        part = part or "name"
        for occ in occurrences:
            if occ["tag"] != tag:
                continue
            value = occ["value"] if part == "full" else occ["parts"].get(part, "")
            if not value or not value.strip():
                continue
            field = {"field_tag": tag[:20], "option": None, "target": part, "value": value.strip(),
                     "path": occ["path"]}
            results.append(field)
    return results


def mx_agent_bics(text: str) -> list[dict[str, Any]]:
    """Distinct BICs of every agent / institution in the message (BAH included)."""
    try:
        root = parse_xml(text)
    except MXParseError:
        return []
    seen: dict[str, dict[str, Any]] = {}
    header = app_header(root)
    if header is not None:
        for role in ("Fr", "To"):
            bic = _bic(_child(header, role))
            if bic and bic not in seen:
                seen[bic] = {"bic_code": bic, "field_tag": "BAH", "option": None,
                             "source": f"Business header {'sender' if role == 'Fr' else 'receiver'}"}
    for occ in mx_occurrences(text):
        if occ["kind"] == "agent" or occ["tag"] in {"Dbtr", "Cdtr"}:
            bic = occ.get("bic")
            if bic and bic not in seen:
                seen[bic] = {"bic_code": bic, "field_tag": occ["tag"][:20], "option": None,
                             "source": occ["label"]}
    normalized = []
    for item in seen.values():
        bic = re.sub(r"[^A-Z0-9]", "", item["bic_code"])
        if len(bic) in (8, 11):
            normalized.append({**item, "bic_code": bic})
    return normalized


def mx_metadata(text: str) -> dict[str, Any]:
    try:
        root = parse_xml(text)
    except MXParseError:
        return {"message_type": "MX-Other", "direction": "UNKNOWN", "sender_bic": None,
                "receiver_bic": None, "message_reference": None, "uetr": None}
    header = app_header(root)
    document = document_element(root)
    reference = _text(_child(header, "BizMsgIdr")) if header is not None else ""
    if not reference:
        reference = _text(_find_local(document, "MsgId"))
    sender = _bic(_child(header, "Fr")) if header is not None else ""
    receiver = _bic(_child(header, "To")) if header is not None else ""
    if not sender:
        sender = _bic(_find_local(document, "InstgAgt"))
    if not receiver:
        receiver = _bic(_find_local(document, "InstdAgt"))
    return {
        "message_type": detect_mx_type(root),
        "full_message_id": full_message_id(root),
        "direction": "UNKNOWN",
        "sender_bic": sender or None,
        "receiver_bic": receiver or None,
        "message_reference": (reference or None) and reference[:100],
        "uetr": _text(_find_local(document, "UETR")) or None,
    }


# ── Business data for the mx_messages table ──────────────────────────────────
TX_CONTAINERS = ("CdtTrfTxInf", "DrctDbtTxInf", "TxInf", "TxDtls")
AMOUNT_ELEMENTS = ("IntrBkSttlmAmt", "RtrdIntrBkSttlmAmt", "InstdAmt", "Amt")
TOTAL_AMOUNT_ELEMENTS = ("TtlIntrBkSttlmAmt", "TtlRtrdIntrBkSttlmAmt")
DATE_ELEMENTS = ("IntrBkSttlmDt", "ReqdExctnDt", "ReqdColltnDt", "ValDt", "BookgDt")
MAX_STORED_TRANSACTIONS = 500


def _clip(value: Any, length: int) -> str | None:
    text = str(value or "").strip()
    return text[:length] or None


def _amount(element: ET.Element | None, names: tuple[str, ...]) -> tuple[Any, str | None]:
    from decimal import Decimal, InvalidOperation
    if element is None:
        return None, None
    for name in names:
        found = _find_local(element, name)
        if found is not None and _text(found):
            try:
                return Decimal(_text(found)), _clip(found.get("Ccy"), 3)
            except InvalidOperation:
                continue
    return None, None


def _date(element: ET.Element | None):
    from datetime import date
    if element is None:
        return None
    for name in DATE_ELEMENTS:
        found = _find_local(element, name)
        if found is None:
            continue
        raw = _text(found) or _text(_find_local(found, "Dt")) or _text(_find_local(found, "DtTm"))
        try:
            return date.fromisoformat(raw[:10]) if raw else None
        except ValueError:
            return None
    return None


def _datetime(raw: str):
    from datetime import datetime
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
    except ValueError:
        return None


def _party(container: ET.Element, document: ET.Element, parents: dict, role: str) -> dict[str, Any]:
    """Name / account / country of Dbtr or Cdtr: inside the transaction first, then document-wide."""
    element = _find_local(container, role)
    if element is None and container is not document:
        element = _find_local(document, role)
    if element is None:
        return {}
    _address_text, country = _address(element)
    return {
        "name": _clip(_first_name(element), 140),
        "account": _clip(_account(parents.get(element), f"{role}Acct"), 34),
        "country": _clip(country, 2),
        "bic": _clip(_bic(element), 11),
    }


def _agent_bic(container: ET.Element, document: ET.Element, role: str) -> str | None:
    element = _find_local(container, role)
    if element is None and container is not document:
        element = _find_local(document, role)
    return _clip(_bic(element), 11) if element is not None else None


def mx_details(text: str) -> dict[str, Any]:
    """Row for mx_messages: business header, group header and payment summary."""
    root = parse_xml(text)
    document = document_element(root)
    header = app_header(root)
    parents = _parent_map(document)
    definition = full_message_id(root) or detect_mx_type(root)
    group = _find_local(document, "GrpHdr")
    containers = [element for element in document.iter() if local(element.tag) in TX_CONTAINERS
                  and not any(local(parent.tag) in TX_CONTAINERS for parent in _ancestors(element, parents))]

    transactions = []
    for container in containers[:MAX_STORED_TRANSACTIONS]:
        amount, currency = _amount(container, AMOUNT_ELEMENTS)
        debtor = _party(container, document, parents, "Dbtr")
        creditor = _party(container, document, parents, "Cdtr")
        transactions.append({
            "end_to_end_id": _clip(_text(_find_local(container, "EndToEndId")), 35),
            "uetr": _clip(_text(_find_local(container, "UETR")), 36),
            "amount": str(amount) if amount is not None else None,
            "currency": currency,
            "debtor": debtor.get("name"), "creditor": creditor.get("name"),
        })

    first = containers[0] if containers else document
    debtor = _party(first, document, parents, "Dbtr")
    creditor = _party(first, document, parents, "Cdtr")
    amount, currency = _amount(first, AMOUNT_ELEMENTS)
    if amount is None:
        amount, currency = _amount(group, TOTAL_AMOUNT_ELEMENTS)
    number = _text(_child(group, "NbOfTxs")) if group is not None else ""
    return {
        "message_definition": _clip(definition, 35) or "unknown",
        "business_area": (definition or "unkn")[:4],
        "business_service": _clip(_text(_child(header, "BizSvc")), 100) if header is not None else None,
        "biz_msg_idr": _clip(_text(_child(header, "BizMsgIdr")), 35) if header is not None else None,
        "msg_id": _clip(_text(_child(group, "MsgId")), 35) if group is not None else None,
        "creation_date_time": _datetime(_text(_child(group, "CreDtTm"))) if group is not None else None,
        "number_of_txs": int(number) if number.isdigit() else (len(containers) or None),
        "from_bic": _clip(_bic(_child(header, "Fr")), 11) if header is not None else None,
        "to_bic": _clip(_bic(_child(header, "To")), 11) if header is not None else None,
        "instructing_agent": _agent_bic(first, document, "InstgAgt"),
        "instructed_agent": _agent_bic(first, document, "InstdAgt"),
        "end_to_end_id": _clip(_text(_find_local(first, "EndToEndId")), 35),
        "uetr": _clip(_text(_find_local(first, "UETR")), 36),
        "debtor_name": debtor.get("name"), "debtor_account": debtor.get("account"),
        "debtor_country": debtor.get("country"), "debtor_agent": _agent_bic(first, document, "DbtrAgt"),
        "creditor_name": creditor.get("name"), "creditor_account": creditor.get("account"),
        "creditor_country": creditor.get("country"), "creditor_agent": _agent_bic(first, document, "CdtrAgt"),
        "settlement_amount": amount, "settlement_currency": currency,
        "settlement_date": _date(first) or _date(document),
        "transactions": transactions,
    }


def _ancestors(element: ET.Element, parents: dict) -> list[ET.Element]:
    chain = []
    current = parents.get(element)
    while current is not None:
        chain.append(current)
        current = parents.get(current)
    return chain
