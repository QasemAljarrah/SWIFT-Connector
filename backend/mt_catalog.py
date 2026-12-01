"""Catalog of SWIFT MT message types (categories 1-9) and their screenable fields.

Each message type lists the tags that are useful for sanctions / name screening:
party fields (names, accounts, addresses), account fields and narrative text.
Tag keys ending in a lowercase ``a`` (for example ``50a``) match every letter
option of that tag (50A, 50F, 50K ...). Other keys (for example ``77B``) match
the exact tag only.

Field selections are stored as ``"<tag>:<part>"`` strings, e.g. ``"59a:name"``.
"""
from __future__ import annotations

from functools import lru_cache

from .mx_catalog import MX_CATEGORY_TITLES, mx_message_catalog, normalize_mx_type

PARTS_BY_KIND = {
    "party": ["name", "account", "address", "full"],
    "account": ["full"],
    "text": ["full"],
}
PART_LABELS = {"name": "Name", "account": "Account", "address": "Address", "full": "Full value"}
# MX field keys are element names (Dbtr, CdtrAgt ...); MT keys are tag numbers.

CATEGORY_TITLES = {
    1: "Category 1 · Customer payments and cheques",
    2: "Category 2 · Financial institution transfers",
    3: "Category 3 · Treasury markets (FX, money markets, derivatives)",
    4: "Category 4 · Collections and cash letters",
    5: "Category 5 · Securities markets",
    6: "Category 6 · Precious metals and syndications",
    7: "Category 7 · Documentary credits and guarantees",
    8: "Category 8 · Travellers cheques",
    9: "Category 9 · Cash management and customer status",
}

# Default label and kind for each tag.
TAG_DEFAULTS: dict[str, tuple[str, str]] = {
    "25": ("Account identification", "account"),
    "25a": ("Account identification", "account"),
    "41a": ("Available with / by", "party"),
    "42a": ("Drawee", "party"),
    "44A": ("Place of taking in charge / dispatch", "text"),
    "44B": ("Place of final destination / delivery", "text"),
    "44E": ("Port of loading / airport of departure", "text"),
    "44F": ("Port of discharge / airport of destination", "text"),
    "45A": ("Description of goods and/or services", "text"),
    "45B": ("Description of goods and/or services (amendment)", "text"),
    "45C": ("Underlying transaction details", "text"),
    "46A": ("Documents required", "text"),
    "46B": ("Documents required (amendment)", "text"),
    "47A": ("Additional conditions", "text"),
    "47B": ("Additional conditions (amendment)", "text"),
    "50": ("Ordering customer", "party"),
    "50a": ("Ordering customer", "party"),
    "50B": ("Non-bank issuer", "party"),
    "51": ("Obligor / instructing party", "party"),
    "51a": ("Sending institution", "party"),
    "52a": ("Ordering institution", "party"),
    "53a": ("Sender's correspondent", "party"),
    "54a": ("Receiver's correspondent", "party"),
    "55a": ("Third reimbursement institution", "party"),
    "56a": ("Intermediary institution", "party"),
    "57a": ("Account with institution", "party"),
    "58a": ("Beneficiary institution", "party"),
    "59": ("Beneficiary", "party"),
    "59a": ("Beneficiary customer", "party"),
    "61": ("Statement line", "text"),
    "70": ("Remittance information", "text"),
    "70a": ("Narrative", "text"),
    "71F": ("Sender's charges", "text"),
    "72": ("Sender to receiver information", "text"),
    "72Z": ("Sender to receiver information", "text"),
    "73": ("Charges / details", "text"),
    "74": ("Instructions", "text"),
    "75": ("Queries", "text"),
    "76": ("Answers", "text"),
    "77A": ("Narrative", "text"),
    "77B": ("Regulatory reporting", "text"),
    "77D": ("Terms and conditions", "text"),
    "77E": ("Proprietary message", "text"),
    "77F": ("EDIFACT message", "text"),
    "77J": ("Discrepancies", "text"),
    "77L": ("Requested local undertaking terms", "text"),
    "77T": ("Envelope contents", "text"),
    "77U": ("Undertaking terms and conditions", "text"),
    "77": ("Narrative / demand statement", "text"),
    "78": ("Instructions to paying/accepting/negotiating bank", "text"),
    "79": ("Narrative", "text"),
    "79Z": ("Narrative", "text"),
    "82a": ("Party A", "party"),
    "83a": ("Fund or instructing party", "party"),
    "84a": ("Dealing branch party A", "party"),
    "85a": ("Dealing branch party B", "party"),
    "86": ("Information to account owner", "text"),
    "86a": ("Intermediary 2", "party"),
    "87a": ("Party B", "party"),
    "88a": ("Broker identification", "party"),
    "95a": ("Party (ISO 15022 qualifier)", "party"),
    "97a": ("Safekeeping / cash account", "account"),
}

# Standard common-group messages (n90-n99) for every category.
COMMON_GROUP = [
    ("90", "Advice of Charges, Interest and Other Adjustments", ["25", "52a", "71F", "72"]),
    ("91", "Request for Payment of Charges, Interest and Other Expenses", ["52a", "57a", "71F", "72"]),
    ("92", "Request for Cancellation", ["79"]),
    ("95", "Queries", ["75", "77A", "79"]),
    ("96", "Answers", ["76", "77A", "79"]),
    ("98", "Proprietary Message", ["77E"]),
    ("99", "Free Format Message", ["79"]),
]

CUSTOMER_PAYMENT = ["50a", "51a", "52a", "53a", "54a", "55a", "56a", "57a", "59a", "70", "72", "77B"]
COVER_PAYMENT = ["50a", "52a", "53a", "54a", "56a", "57a", "58a", "59a", "70", "72"]
FI_TRANSFER = ["52a", "53a", "54a", "56a", "57a", "58a", "72"]
TREASURY = ["82a", "87a", "83a", "53a", "86a", "56a", "57a", "58a", "72"]
SECURITIES = ["95a", "97a", "70a"]
METALS = ["82a", "87a", "83a", "53a", "56a", "57a", "58a", "72"]
SYNDICATION = ["82a", "87a", "53a", "56a", "57a", "58a", "77D", "72"]
TRAVELLERS = ["51a", "52a", "53a", "58a", "59", "72", "77A"]

# (message type, title, category, tags, label overrides)
MESSAGE_TYPE_DEFS: list[tuple[str, str, int, list[str], dict[str, str]]] = [
    # Category 1
    ("MT101", "Request for Transfer", 1, ["50a", "51a", "52a", "56a", "57a", "59a", "70", "77B"],
     {"50a": "Instructing party / ordering customer", "52a": "Account servicing institution"}),
    ("MT102", "Multiple Customer Credit Transfer", 1, ["50a", "51a", "52a", "53a", "54a", "57a", "59a", "70", "72", "77B"], {}),
    ("MT102STP", "Multiple Customer Credit Transfer (STP)", 1, ["50a", "52a", "53a", "54a", "57a", "59a", "70", "72", "77B"], {}),
    ("MT103", "Single Customer Credit Transfer", 1, CUSTOMER_PAYMENT, {}),
    ("MT103STP", "Single Customer Credit Transfer (STP)", 1, [t for t in CUSTOMER_PAYMENT if t != "51a"], {}),
    ("MT103REMIT", "Single Customer Credit Transfer (REMIT)", 1, CUSTOMER_PAYMENT + ["77T"], {}),
    ("MT104", "Direct Debit and Request for Debit Transfer", 1, ["50a", "51a", "52a", "53a", "57a", "59a", "70", "72", "77B"],
     {"50a": "Instructing party / creditor", "52a": "Creditor's bank", "57a": "Debtor's bank", "59a": "Debtor"}),
    ("MT105", "EDIFACT Envelope", 1, ["77F"], {}),
    ("MT107", "General Direct Debit Message", 1, ["50a", "51a", "52a", "53a", "57a", "59a", "70", "72", "77B"],
     {"50a": "Instructing party / creditor", "52a": "Creditor's bank", "57a": "Debtor's bank", "59a": "Debtor"}),
    ("MT110", "Advice of Cheque(s)", 1, ["50a", "52a", "53a", "54a", "59", "72"],
     {"50a": "Payer", "52a": "Drawer bank", "59": "Payee"}),
    ("MT111", "Request for Stop Payment of a Cheque", 1, ["52a", "59", "75"], {"52a": "Drawer bank", "59": "Payee"}),
    ("MT112", "Status of a Request for Stop Payment of a Cheque", 1, ["52a", "59", "76"], {"52a": "Drawer bank", "59": "Payee"}),
    # Category 2
    ("MT200", "Financial Institution Transfer for its Own Account", 2, ["53a", "56a", "57a", "72"], {}),
    ("MT201", "Multiple Financial Institution Transfer for its Own Account", 2, ["53a", "56a", "57a", "72"], {}),
    ("MT202", "General Financial Institution Transfer", 2, FI_TRANSFER, {}),
    ("MT202COV", "General Financial Institution Transfer (Cover)", 2, COVER_PAYMENT,
     {"50a": "Underlying ordering customer", "59a": "Underlying beneficiary customer"}),
    ("MT203", "Multiple General Financial Institution Transfer", 2, FI_TRANSFER, {}),
    ("MT204", "Financial Markets Direct Debit Message", 2, ["53a", "57a", "58a", "72"], {"53a": "Debit institution"}),
    ("MT205", "Financial Institution Transfer Execution", 2, ["52a", "53a", "56a", "57a", "58a", "72"], {}),
    ("MT205COV", "Financial Institution Transfer Execution (Cover)", 2, ["50a", "52a", "53a", "56a", "57a", "58a", "59a", "70", "72"],
     {"50a": "Underlying ordering customer", "59a": "Underlying beneficiary customer"}),
    ("MT206", "Cheque Truncation Message", 2, ["50a", "52a", "59", "72"], {"50a": "Drawer", "59": "Payee"}),
    ("MT207", "Request for Financial Institution Transfer", 2, ["51a", "52a", "56a", "57a", "58a", "72"], {}),
    ("MT210", "Notice to Receive", 2, ["25", "50a", "52a", "56a"], {}),
    # Category 3
    ("MT300", "Foreign Exchange Confirmation", 3, TREASURY + ["88a"], {}),
    ("MT304", "Advice/Instruction of a Third Party Deal", 3, TREASURY, {}),
    ("MT305", "Foreign Currency Option Confirmation", 3, TREASURY, {}),
    ("MT306", "Foreign Currency Option Confirmation (Exotic)", 3, TREASURY, {}),
    ("MT307", "Advice/Instruction of a Third Party FX Deal", 3, TREASURY, {}),
    ("MT308", "Instruction for a Gross/Net Settlement of Third Party FX Deals", 3, TREASURY, {}),
    ("MT320", "Fixed Loan/Deposit Confirmation", 3, TREASURY, {}),
    ("MT321", "Instruction to Settle a Third Party Loan/Deposit", 3, TREASURY, {}),
    ("MT330", "Call/Notice Loan/Deposit Confirmation", 3, TREASURY, {}),
    ("MT340", "Forward Rate Agreement Confirmation", 3, TREASURY, {}),
    ("MT341", "Forward Rate Agreement Settlement Confirmation", 3, TREASURY, {}),
    ("MT350", "Advice of Loan/Deposit Interest Payment", 3, TREASURY, {}),
    ("MT360", "Single Currency Interest Rate Derivative Confirmation", 3, TREASURY, {}),
    ("MT361", "Cross Currency Interest Rate Swap Confirmation", 3, TREASURY, {}),
    ("MT362", "Interest Rate Reset/Advice of Payment", 3, TREASURY, {}),
    ("MT364", "Single Currency Interest Rate Derivative Termination/Recouponing", 3, TREASURY, {}),
    ("MT365", "Cross Currency Interest Rate Swap Termination/Recouponing", 3, TREASURY, {}),
    ("MT370", "Netting Position Advice", 3, TREASURY, {}),
    ("MT380", "Foreign Exchange Order", 3, ["82a", "87a", "95a", "97a", "70a"], {}),
    ("MT381", "Foreign Exchange Order Confirmation", 3, ["82a", "87a", "95a", "97a", "70a"], {}),
    # Category 4
    ("MT400", "Advice of Payment", 4, ["52a", "53a", "54a", "57a", "58a", "72", "73"], {"52a": "Ordering bank"}),
    ("MT405", "Clean Collection", 4, ["50a", "52a", "57a", "59a", "70", "72"],
     {"50a": "Creditor", "52a": "Creditor's bank", "57a": "Debtor's bank", "59a": "Debtor"}),
    ("MT410", "Acknowledgement", 4, ["72"], {}),
    ("MT412", "Advice of Acceptance", 4, ["72"], {}),
    ("MT416", "Advice of Non-Payment/Non-Acceptance", 4, ["51a", "53a", "71F", "77A"], {}),
    ("MT420", "Tracer", 4, ["72"], {}),
    ("MT422", "Advice of Fate and Request for Instructions", 4, ["72", "75", "76"], {}),
    ("MT430", "Amendment of Instructions", 4, ["59", "72", "74"], {"59": "Drawee"}),
    ("MT450", "Cash Letter Credit Advice", 4, ["72"], {}),
    ("MT455", "Cash Letter Credit Adjustment Advice", 4, ["72", "77A"], {}),
    ("MT456", "Advice of Dishonour", 4, ["72", "77A"], {}),
    # Category 5
    *[(mt, title, 5, SECURITIES, {}) for mt, title in [
        ("MT500", "Instruction to Register"), ("MT501", "Confirmation of Registration or Modification"),
        ("MT502", "Order to Buy or Sell"), ("MT503", "Collateral Claim"), ("MT504", "Collateral Proposal"),
        ("MT505", "Collateral Substitution"), ("MT506", "Collateral and Exposure Statement"),
        ("MT507", "Collateral Status and Processing Advice"), ("MT508", "Intra-Position Advice"),
        ("MT509", "Trade Status Message"), ("MT510", "Registration Status and Processing Advice"),
        ("MT513", "Client Advice of Execution"), ("MT514", "Trade Allocation Instruction"),
        ("MT515", "Client Confirmation of Purchase or Sale"), ("MT516", "Securities Loan Confirmation"),
        ("MT517", "Trade Confirmation Affirmation"), ("MT518", "Market-Side Securities Trade Confirmation"),
        ("MT519", "Modification of Client Details"), ("MT524", "Intra-Position Instruction"),
        ("MT527", "Triparty Collateral Instruction"), ("MT530", "Transaction Processing Command"),
        ("MT535", "Statement of Holdings"), ("MT536", "Statement of Transactions"),
        ("MT537", "Statement of Pending Transactions"), ("MT538", "Statement of Intra-Position Advices"),
        ("MT540", "Receive Free"), ("MT541", "Receive Against Payment"), ("MT542", "Deliver Free"),
        ("MT543", "Deliver Against Payment"), ("MT544", "Receive Free Confirmation"),
        ("MT545", "Receive Against Payment Confirmation"), ("MT546", "Deliver Free Confirmation"),
        ("MT547", "Deliver Against Payment Confirmation"), ("MT548", "Settlement Status and Processing Advice"),
        ("MT549", "Request for Statement/Status Advice"), ("MT558", "Triparty Collateral Status and Processing Advice"),
        ("MT559", "Paying Agent's Claim"), ("MT564", "Corporate Action Notification"),
        ("MT565", "Corporate Action Instruction"), ("MT566", "Corporate Action Confirmation"),
        ("MT567", "Corporate Action Status and Processing Advice"), ("MT568", "Corporate Action Narrative"),
        ("MT569", "Triparty Collateral and Exposure Statement"), ("MT575", "Report of Combined Activity"),
        ("MT576", "Statement of Open Orders"), ("MT578", "Settlement Allegement"),
        ("MT586", "Statement of Settlement Allegements"),
    ]],
    # Category 6
    ("MT600", "Precious Metal Trade Confirmation", 6, METALS, {}),
    ("MT601", "Precious Metal Option Confirmation", 6, METALS, {}),
    ("MT604", "Precious Metal Transfer/Delivery Order", 6, METALS, {}),
    ("MT605", "Precious Metal Notice to Receive", 6, METALS, {}),
    ("MT606", "Precious Metal Debit Advice", 6, METALS, {}),
    ("MT607", "Precious Metal Credit Advice", 6, METALS, {}),
    ("MT608", "Statement of a Metal Account", 6, ["25", "61", "86"], {}),
    ("MT643", "Notice of Drawdown/Renewal", 6, SYNDICATION, {"82a": "Agent", "87a": "Borrower"}),
    ("MT644", "Advice of Rate and Amount Fixing", 6, SYNDICATION, {"82a": "Agent", "87a": "Borrower"}),
    ("MT645", "Notice of Fee Due", 6, SYNDICATION, {"82a": "Agent", "87a": "Borrower"}),
    ("MT646", "Payment of Principal and/or of Interest", 6, SYNDICATION, {"82a": "Agent", "87a": "Borrower"}),
    ("MT649", "General Syndicated Facility Message", 6, ["82a", "87a", "79"], {"82a": "Agent", "87a": "Borrower"}),
    # Category 7
    ("MT700", "Issue of a Documentary Credit", 7,
     ["50", "59", "51a", "52a", "41a", "42a", "53a", "57a", "58a", "44A", "44E", "44F", "44B", "45A", "46A", "47A", "78", "72Z"],
     {"50": "Applicant", "51a": "Applicant bank", "52a": "Issuing bank", "53a": "Reimbursing bank",
      "57a": "Advise through bank", "58a": "Requested confirmation party"}),
    ("MT701", "Issue of a Documentary Credit (continuation)", 7, ["45A", "46A", "47A"], {}),
    ("MT705", "Pre-Advice of a Documentary Credit", 7, ["50", "59", "41a", "57a", "44A", "44E", "44F", "44B", "45A", "79Z"],
     {"50": "Applicant", "57a": "Advise through bank"}),
    ("MT707", "Amendment to a Documentary Credit", 7, ["50B", "52a", "59", "44A", "44E", "44F", "44B", "45B", "46B", "47B", "72Z"],
     {"52a": "Issuing bank"}),
    ("MT708", "Amendment to a Documentary Credit (continuation)", 7, ["45B", "46B", "47B"], {}),
    ("MT710", "Advice of a Third Bank's or a Non-Bank's Documentary Credit", 7,
     ["50", "59", "50B", "51a", "52a", "41a", "42a", "53a", "57a", "58a", "44A", "44E", "44F", "44B", "45A", "46A", "47A", "78", "72Z"],
     {"50": "Applicant", "51a": "Applicant bank", "52a": "Issuing bank", "53a": "Reimbursing bank",
      "57a": "Advise through bank", "58a": "Requested confirmation party"}),
    ("MT711", "Advice of a Third Bank's Documentary Credit (continuation)", 7, ["45A", "46A", "47A"], {}),
    ("MT720", "Transfer of a Documentary Credit", 7,
     ["50", "59", "52a", "41a", "42a", "53a", "57a", "58a", "44A", "44E", "44F", "44B", "45A", "46A", "47A", "78", "72Z"],
     {"50": "First beneficiary", "59": "Second beneficiary", "52a": "Issuing bank of original credit"}),
    ("MT721", "Transfer of a Documentary Credit (continuation)", 7, ["45A", "46A", "47A"], {}),
    ("MT730", "Acknowledgement", 7, ["57a", "72Z", "79Z"], {}),
    ("MT732", "Advice of Discharge", 7, ["72Z"], {}),
    ("MT734", "Advice of Refusal", 7, ["57a", "72Z", "77J", "77B"], {}),
    ("MT740", "Authorisation to Reimburse", 7, ["58a", "59", "41a", "42a", "72Z"], {"58a": "Negotiating bank"}),
    ("MT742", "Reimbursement Claim", 7, ["52a", "57a", "58a", "72Z"], {"52a": "Issuing bank"}),
    ("MT744", "Notice of Non-Conforming Reimbursement Claim", 7, ["52a", "58a", "72Z", "73"], {"52a": "Issuing bank"}),
    ("MT747", "Amendment to an Authorisation to Reimburse", 7, ["59", "72Z", "77"], {}),
    ("MT750", "Advice of Discrepancy", 7, ["57a", "72Z", "77J"], {}),
    ("MT752", "Authorisation to Pay, Accept or Negotiate", 7, ["53a", "54a", "72Z"], {}),
    ("MT754", "Advice of Payment/Acceptance/Negotiation", 7, ["52a", "53a", "57a", "58a", "72Z", "77"], {"52a": "Issuing bank"}),
    ("MT756", "Advice of Reimbursement or Payment", 7, ["53a", "54a", "72Z"], {}),
    ("MT759", "Ancillary Trade Structured Message", 7, ["52a", "58a", "79Z", "72Z"], {}),
    ("MT760", "Issue of a Demand Guarantee / Standby Letter of Credit", 7,
     ["50", "51", "52a", "56a", "57a", "59a", "45C", "77U", "77L", "72Z"],
     {"50": "Applicant", "52a": "Issuer", "56a": "Advising bank", "57a": "Advise through bank", "59a": "Beneficiary"}),
    ("MT761", "Issue of a Demand Guarantee / Standby LC (continuation)", 7, ["77U", "77L"], {}),
    ("MT765", "Guarantee / Standby Letter of Credit Demand", 7, ["50", "52a", "59a", "77", "72Z"],
     {"50": "Applicant", "52a": "Issuer", "59a": "Beneficiary"}),
    ("MT767", "Guarantee / Standby Letter of Credit Amendment", 7, ["52a", "59a", "77U", "77L", "72Z"],
     {"52a": "Issuer", "59a": "Beneficiary"}),
    ("MT768", "Acknowledgement of a Guarantee / Standby Message", 7, ["72Z"], {}),
    ("MT769", "Advice of Reduction or Release", 7, ["72Z"], {}),
    ("MT775", "Amendment to a Demand Guarantee / Standby LC (continuation)", 7, ["77U", "77L"], {}),
    ("MT785", "Guarantee / Standby Letter of Credit Non-Extension Notification", 7, ["52a", "59a", "72Z"],
     {"52a": "Issuer", "59a": "Beneficiary"}),
    ("MT786", "Guarantee / Standby Letter of Credit Demand Refusal", 7, ["52a", "77J", "72Z"], {"52a": "Issuer"}),
    ("MT787", "Guarantee / Standby Letter of Credit Amendment Response", 7, ["52a", "72Z"], {"52a": "Issuer"}),
    # Category 8
    ("MT800", "T/C Sales and Settlement Advice (Single)", 8, TRAVELLERS, {}),
    ("MT801", "T/C Multiple Sales Advice", 8, TRAVELLERS, {}),
    ("MT802", "T/C Settlement Advice", 8, TRAVELLERS, {}),
    ("MT810", "T/C Refund Request", 8, TRAVELLERS, {}),
    ("MT812", "T/C Refund Authorisation", 8, TRAVELLERS, {}),
    ("MT813", "T/C Refund Confirmation", 8, TRAVELLERS, {}),
    ("MT820", "Request for T/C Stock", 8, TRAVELLERS, {}),
    ("MT821", "T/C Inventory Addition", 8, TRAVELLERS, {}),
    ("MT822", "Trust Receipt Acknowledgement", 8, TRAVELLERS, {}),
    ("MT823", "T/C Inventory Transfer", 8, TRAVELLERS, {}),
    ("MT824", "T/C Inventory Destruction/Cancellation Notice", 8, TRAVELLERS, {}),
    # Category 9
    ("MT900", "Confirmation of Debit", 9, ["25a", "52a", "72"], {}),
    ("MT910", "Confirmation of Credit", 9, ["25a", "50a", "52a", "56a", "72"], {}),
    ("MT920", "Request Message", 9, ["25"], {}),
    ("MT935", "Rate Change Advice", 9, ["25", "72"], {}),
    ("MT940", "Customer Statement Message", 9, ["25a", "61", "86"], {}),
    ("MT941", "Balance Report", 9, ["25a", "86"], {}),
    ("MT942", "Interim Transaction Report", 9, ["25a", "61", "86"], {}),
    ("MT950", "Statement Message", 9, ["25", "61"], {}),
    ("MT970", "Netting Statement", 9, ["25", "61"], {}),
    ("MT971", "Netting Balance Report", 9, ["25"], {}),
    ("MT972", "Netting Interim Statement", 9, ["25", "61"], {}),
    ("MT973", "Netting Request Message", 9, ["25"], {}),
    ("MT985", "Status Enquiry", 9, ["57a", "59", "75"], {"59": "Enquired party"}),
    ("MT986", "Status Report", 9, ["57a", "59", "79"], {"59": "Enquired party"}),
]

OTHER_TYPE = ("Other", "Any other FIN message type (generic fields)", 0,
              ["50a", "52a", "53a", "54a", "56a", "57a", "58a", "59a", "70", "72", "79"], {})


def _build_entry(mt: str, title: str, category: int, tags: list[str], overrides: dict[str, str]) -> dict:
    fields = []
    for tag in dict.fromkeys(tags):
        label, kind = TAG_DEFAULTS[tag]
        fields.append({"tag": tag, "label": overrides.get(tag, label), "kind": kind, "parts": PARTS_BY_KIND[kind]})
    return {"type": mt, "title": title, "category": category, "family": "MT", "fields": fields}


@lru_cache(maxsize=1)
def message_catalog() -> dict[str, dict]:
    entries = [_build_entry(*item) for item in MESSAGE_TYPE_DEFS]
    for category in range(1, 10):
        for suffix, title, tags in COMMON_GROUP:
            entries.append(_build_entry(f"MT{category}{suffix}", title, category, tags, {}))
    entries.append(_build_entry(*OTHER_TYPE))
    entries.sort(key=lambda item: (item["category"] or 99, item["type"]))
    catalog = {entry["type"]: entry for entry in entries}
    catalog.update(mx_message_catalog())
    return catalog


def catalog_payload() -> dict:
    mt_categories = [{"id": key, "title": value, "family": "MT"} for key, value in CATEGORY_TITLES.items()]
    mt_categories.append({"id": 0, "title": "Other FIN message types", "family": "MT"})
    mx_categories = [{"id": key, "title": value, "family": "MX"} for key, value in MX_CATEGORY_TITLES.items()]
    return {
        "families": [{"id": "MT", "title": "MT · SWIFT FIN"}, {"id": "MX", "title": "MX · ISO 20022"}],
        "categories": mt_categories + mx_categories,
        "part_labels": PART_LABELS,
        "message_types": list(message_catalog().values()),
    }


def normalize_type(value: str) -> str | None:
    value = (value or "").strip()
    if value.lower() == "other":
        return "Other"
    upper = value.upper()
    if upper in message_catalog():
        return upper
    return normalize_mx_type(value)


def is_mx_type(message_type: str | None) -> bool:
    entry = message_catalog().get(message_type or "")
    return bool(entry and entry.get("family") == "MX")


def resolve_configured_type(detected: str, config: dict | None) -> str:
    """Pick the settings entry that applies to a detected message type.

    Exact variant first (MT103STP, pacs.009COV), then its base type (MT103,
    pacs.009), then the family's catch-all (Other / MX-Other). This keeps a
    variant from bypassing screening when only its base type is configured.
    """
    types = (config or {}).get("types") or {}

    def active(name: str) -> bool:
        setting = types.get(name) or {}
        return bool(setting.get("enabled"))

    if not detected or detected == "UNKNOWN":
        return detected
    if active(detected):
        return detected
    if detected.startswith("MT"):
        base = detected[:5]
        catch_all = "Other"
    else:
        base = detected.replace("COV", "")
        catch_all = "MX-Other"
    if base != detected and active(base):
        return base
    if active(catch_all):
        return catch_all
    return detected


def valid_field_keys(message_type: str) -> set[str]:
    entry = message_catalog().get(message_type)
    if not entry:
        return set()
    return {f"{field['tag']}:{part}" for field in entry["fields"] for part in field["parts"]}


def field_label(message_type: str, key: str) -> str:
    tag, _, part = key.partition(":")
    entry = message_catalog().get(message_type) or {"fields": []}
    field = next((item for item in entry["fields"] if item["tag"] == tag), None)
    if entry.get("family") == "MX":
        base = f"<{tag}> {field['label']}" if field else f"<{tag}>"
    else:
        base = f":{tag}: {field['label']}" if field else f":{tag}:"
    return f"{base} · {PART_LABELS.get(part, part)}"


# Mapping from the previous flat field identifiers to the per-type field keys.
LEGACY_FIELD_MAP = {
    "ordering_customer_name": ["50a:name", "50:name"],
    "ordering_customer_account": ["50a:account", "50:account"],
    "ordering_customer_address": ["50a:address", "50:address"],
    "ordering_institution_name": ["52a:name"],
    "sender_correspondent_name": ["53a:name"],
    "receiver_correspondent_name": ["54a:name"],
    "third_reimbursement_institution_name": ["55a:name"],
    "intermediary_institution_name": ["56a:name"],
    "account_with_institution_name": ["57a:name"],
    "beneficiary_institution_name": ["58a:name"],
    "beneficiary_name": ["59a:name", "59:name"],
    "beneficiary_account": ["59a:account", "59:account"],
    "beneficiary_address": ["59a:address", "59:address"],
    "statement_account_number": ["25:full", "25a:full"],
}


def migrate_legacy_config(legacy: dict) -> dict:
    """Convert {message_types: [...], selected_fields: [...]} to the per-type format."""
    types: dict[str, dict] = {}
    for raw_type in legacy.get("message_types") or []:
        mt = normalize_type(str(raw_type))
        if not mt:
            continue
        allowed = valid_field_keys(mt)
        fields = []
        for legacy_id in legacy.get("selected_fields") or []:
            for candidate in LEGACY_FIELD_MAP.get(legacy_id, []):
                if candidate in allowed and candidate not in fields:
                    fields.append(candidate)
        types[mt] = {"enabled": bool(fields), "fields": fields}
    return {"types": types}
