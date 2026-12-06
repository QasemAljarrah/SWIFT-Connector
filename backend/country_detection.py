"""Local Country Detection: find high-risk countries in a SWIFT message without
calling the external screening API.

Everything runs against local reference data:

* ``risk_countries``          the bank's risk list (Black List, Grey List, ...)
* ``swift_bic_directory``     BIC -> institution, city and country
* ``country_detection_aliases`` extra names the bank adds itself

How a country is found (each finding is a *signal* with a confidence):

=====================  ====================================================  ==========
Source                 Example                                               Confidence
=====================  ====================================================  ==========
BIC                    MELIIRTH in block 2 or :57A:  -> IR (ISO 9362 5-6)    95-100
Structured code        :50F: 3/IR/TEHRAN, :77B: /BENEFRES/IR, MX <Ctry>      95-98
IBAN                   IR820540102680020817909002 (mod-97 checked)           98 (60 if bad check digits)
Currency               :32A: ...IRR1000, or Ccy="SYP"                        85
Country name / alias   "ISLAMIC REPUBLIC OF IRAN", "BURMA", "DPRK"           70-92
City                   "PYONGYANG", "DAMASCUS" (from the BIC directory)      55-70
Obfuscated spelling    "I R A N", "1RAN", "AFGANISTAN", "N0RTH KOREA"         72-80
=====================  ====================================================  ==========

Signals for the same country are combined with a noisy-OR
(1 - (1-a)(1-b)...), so two independent weak signals make a strong one.
A country on the risk list whose combined confidence reaches the threshold
is a *hit*; the action for its risk category (HOLD / FLAG / LOG) decides
what happens to the message.

Ambiguity is handled explicitly: words that are also common personal names
or other places (OMAR, JORDAN, CHAD, GEORGIA, ...) are ignored on party
*name* lines and down-weighted elsewhere, and a city must be unique to one
country in the BIC directory to be used at all.
"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable
from xml.etree import ElementTree

ACTIONS = ("HOLD", "FLAG", "LOG")
ACTION_RANK = {"HOLD": 3, "FLAG": 2, "LOG": 1, None: 0}

SOURCES = {
    "structured_codes": "Country codes in structured fields",
    "iban": "IBAN country prefix",
    "currency": "Payment currency",
    "country_names": "Country names and aliases",
    "cities": "City names",
    "fuzzy": "Misspelled or disguised names",
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "detect_bic_country": True,
    "detect_message_countries": True,
    "sources": {key: True for key in SOURCES},
    "min_confidence": 70,
    "actions": {},              # risk_category -> HOLD | FLAG | LOG
    "ignore_countries": [],     # ISO alpha-2 codes never flagged (e.g. the bank's home country)
}

# Default action per risk level when a category has no explicit action.
LEVEL_ACTION = {"CRITICAL": "HOLD", "HIGH": "FLAG", "MEDIUM": "FLAG", "LOW": "LOG"}

# Currency codes whose first two letters are not a country.
NON_COUNTRY_CURRENCIES = {"EUR", "XAF", "XOF", "XPF", "XCD", "XDR", "XAU", "XAG", "XPT", "XPD", "XSU", "XUA", "XBA", "XBB", "XBC", "XBD", "XTS", "XXX"}

# Words that are country names *and* common personal names or other places.
AMBIGUOUS_WORDS = {
    "OMAR", "OMAN", "JORDAN", "CHAD", "GEORGIA", "MALI", "NIGER", "TURKEY", "PANAMA", "GUINEA",
    "VICTORIA", "INDIA", "CHINA", "TRIPOLI", "ADEN", "JUBA", "HOMS",
}

# Words never used as a city signal, even when the BIC directory lists them.
CITY_STOPWORDS = {
    "BANK", "CITY", "CENTRAL", "UNION", "SAINT", "SANTA", "GENERAL", "NATIONAL", "INTERNATIONAL",
    "STREET", "ROAD", "MAIN", "NORTH", "SOUTH", "EAST", "WEST", "CENTER", "CENTRE", "VICTORIA",
    "PORT", "LIMITED", "TRADE", "TRADING", "GLOBAL", "CAPITAL", "ROYAL", "UNITED", "PEOPLES",
    "COMMERCIAL", "OFFICE", "BRANCH", "HOUSE", "TOWER", "PLAZA", "AVENUE", "GARDEN", "GARDENS",
    "BEACH", "ISLAND", "VALLEY", "MARINA", "HARBOUR", "HARBOR", "AIRPORT", "DISTRICT",
}

# Extra names for countries that commonly appear on sanctions / FATF lists.
# Applied only when the country is on the bank's risk list.
BUILTIN_ALIASES: dict[str, dict[str, list[str]]] = {
    "IR": {"NAME": ["IRAN", "ISLAMIC REPUBLIC OF IRAN", "IRAN ISLAMIC REPUBLIC OF", "PERSIA", "ايران", "إيران"],
           "DEMONYM": ["IRANIAN", "PERSIAN"], "CITY": ["TEHRAN", "TEHERAN", "ISFAHAN", "MASHHAD", "TABRIZ", "SHIRAZ", "BANDAR ABBAS", "KISH ISLAND", "طهران"]},
    "KP": {"NAME": ["NORTH KOREA", "DPRK", "D P R K", "DEMOCRATIC PEOPLES REPUBLIC OF KOREA", "KOREA DPR", "KOREA DEMOCRATIC PEOPLES REPUBLIC",
                    "KOREA NORTH", "كوريا الشمالية"],
           "DEMONYM": ["NORTH KOREAN"], "CITY": ["PYONGYANG", "NAMPO", "SINUIJU", "RASON"]},
    "SY": {"NAME": ["SYRIA", "SYRIAN ARAB REPUBLIC", "سوريا", "سورية"], "DEMONYM": ["SYRIAN"],
           "CITY": ["DAMASCUS", "ALEPPO", "HOMS", "LATAKIA", "TARTUS", "دمشق", "حلب"]},
    "CU": {"NAME": ["CUBA", "REPUBLIC OF CUBA"], "DEMONYM": ["CUBAN"], "CITY": ["HAVANA", "LA HABANA", "SANTIAGO DE CUBA"]},
    "RU": {"NAME": ["RUSSIA", "RUSSIAN FEDERATION", "ROSSIYA", "روسيا"], "DEMONYM": ["RUSSIAN"],
           "CITY": ["MOSCOW", "MOSKVA", "SAINT PETERSBURG", "ST PETERSBURG", "SANKT PETERBURG", "NOVOSIBIRSK", "YEKATERINBURG", "KALININGRAD", "VLADIVOSTOK"]},
    "BY": {"NAME": ["BELARUS", "BYELORUSSIA", "BELORUSSIA"], "DEMONYM": ["BELARUSIAN"], "CITY": ["MINSK"]},
    "MM": {"NAME": ["MYANMAR", "BURMA", "REPUBLIC OF THE UNION OF MYANMAR"], "DEMONYM": ["BURMESE"], "CITY": ["YANGON", "RANGOON", "NAYPYIDAW", "NAY PYI TAW", "MANDALAY"]},
    "VE": {"NAME": ["VENEZUELA", "BOLIVARIAN REPUBLIC OF VENEZUELA"], "DEMONYM": ["VENEZUELAN"], "CITY": ["CARACAS", "MARACAIBO"]},
    "YE": {"NAME": ["YEMEN", "REPUBLIC OF YEMEN", "اليمن"], "DEMONYM": ["YEMENI"], "CITY": ["SANAA", "SANA A", "HODEIDAH", "صنعاء"]},
    "IQ": {"NAME": ["IRAQ", "REPUBLIC OF IRAQ", "العراق"], "DEMONYM": ["IRAQI"], "CITY": ["BAGHDAD", "BASRA", "BASRAH", "ERBIL", "MOSUL", "بغداد"]},
    "LY": {"NAME": ["LIBYA", "STATE OF LIBYA", "LIBYAN ARAB JAMAHIRIYA", "ليبيا"], "DEMONYM": ["LIBYAN"], "CITY": ["BENGHAZI", "MISRATA"]},
    "LB": {"NAME": ["LEBANON", "LEBANESE REPUBLIC", "لبنان"], "DEMONYM": ["LEBANESE"], "CITY": ["BEIRUT", "بيروت"]},
    "AF": {"NAME": ["AFGHANISTAN", "ISLAMIC EMIRATE OF AFGHANISTAN"], "DEMONYM": ["AFGHAN"], "CITY": ["KABUL", "KANDAHAR", "HERAT"]},
    "SS": {"NAME": ["SOUTH SUDAN", "REPUBLIC OF SOUTH SUDAN"], "DEMONYM": ["SOUTH SUDANESE"], "CITY": ["JUBA"]},
    "SD": {"NAME": ["SUDAN", "REPUBLIC OF THE SUDAN"], "DEMONYM": ["SUDANESE"], "CITY": ["KHARTOUM", "OMDURMAN"]},
    "CD": {"NAME": ["DR CONGO", "DRC", "DEMOCRATIC REPUBLIC OF THE CONGO", "DEMOCRATIC REPUBLIC OF CONGO", "CONGO KINSHASA", "ZAIRE"], "CITY": ["KINSHASA", "LUBUMBASHI", "GOMA"]},
    "CF": {"NAME": ["CENTRAL AFRICAN REPUBLIC"], "CITY": ["BANGUI"]},
    "CI": {"NAME": ["IVORY COAST", "COTE D IVOIRE", "COTE DIVOIRE"], "DEMONYM": ["IVORIAN"], "CITY": ["ABIDJAN", "YAMOUSSOUKRO"]},
    "LA": {"NAME": ["LAOS", "LAO PDR", "LAO PEOPLES DEMOCRATIC REPUBLIC"], "DEMONYM": ["LAOTIAN"], "CITY": ["VIENTIANE"]},
    "HT": {"NAME": ["HAITI", "REPUBLIC OF HAITI"], "DEMONYM": ["HAITIAN"], "CITY": ["PORT AU PRINCE"]},
    "ML": {"NAME": ["MALI", "REPUBLIC OF MALI"], "DEMONYM": ["MALIAN"], "CITY": ["BAMAKO"]},
    "SO": {"NAME": ["SOMALIA", "FEDERAL REPUBLIC OF SOMALIA"], "DEMONYM": ["SOMALI"], "CITY": ["MOGADISHU"]},
    "NI": {"NAME": ["NICARAGUA"], "DEMONYM": ["NICARAGUAN"], "CITY": ["MANAGUA"]},
    "ER": {"NAME": ["ERITREA"], "DEMONYM": ["ERITREAN"], "CITY": ["ASMARA"]},
    "ZW": {"NAME": ["ZIMBABWE"], "DEMONYM": ["ZIMBABWEAN"], "CITY": ["HARARE"]},
    "VN": {"NAME": ["VIETNAM", "VIET NAM"], "DEMONYM": ["VIETNAMESE"], "CITY": ["HANOI", "HO CHI MINH CITY", "SAIGON"]},
    "TZ": {"NAME": ["TANZANIA", "UNITED REPUBLIC OF TANZANIA"], "DEMONYM": ["TANZANIAN"], "CITY": ["DAR ES SALAAM", "DODOMA"]},
    "BO": {"NAME": ["BOLIVIA", "PLURINATIONAL STATE OF BOLIVIA"], "DEMONYM": ["BOLIVIAN"], "CITY": ["LA PAZ", "SANTA CRUZ DE LA SIERRA"]},
    "NG": {"NAME": ["NIGERIA", "FEDERAL REPUBLIC OF NIGERIA"], "DEMONYM": ["NIGERIAN"], "CITY": ["LAGOS", "ABUJA"]},
    "ZA": {"NAME": ["SOUTH AFRICA", "REPUBLIC OF SOUTH AFRICA", "RSA"], "DEMONYM": ["SOUTH AFRICAN"], "CITY": ["JOHANNESBURG", "PRETORIA", "CAPE TOWN", "DURBAN"]},
    "PH": {"NAME": ["PHILIPPINES", "REPUBLIC OF THE PHILIPPINES"], "DEMONYM": ["FILIPINO"], "CITY": ["MANILA", "MAKATI", "CEBU"]},
}

# MT tags that carry a BIC on their own line in option A (and similar).
BIC_RE = re.compile(r"^[A-Z]{4}([A-Z]{2})[A-Z0-9]{2}(?:[A-Z0-9]{3})?$")
IBAN_RE = re.compile(r"\b([A-Z]{2})(\d{2})([A-Z0-9]{10,30})\b")
STRUCTURED_LINE_RE = re.compile(r"^[3567]/([A-Z]{2})(?:/|$)")
PARTY_ID_RE = re.compile(r"^/?(?:ARNU|CCPT|CUST|DRLC|EMPL|NIDN|SOSE|TXID)/([A-Z]{2})/")
REG_REPORT_RE = re.compile(r"/(?:ORDERRES|BENEFRES|OBR|BNR)/([A-Z]{2})\b")
CCY_AMOUNT_TAGS = {"32A": 6, "32B": 0, "33B": 0, "71F": 0, "71G": 0, "32D": 6, "34F": 0}
MX_COUNTRY_ELEMENTS = {"Ctry", "CtryOfRes", "CtryOfBirth", "CtryCd", "CtryOfIncorprtn", "RsdncCtry"}
MX_BIC_ELEMENTS = {"BICFI", "AnyBIC", "BIC", "BICOrBEI"}
MX_ADDRESS_ELEMENTS = {"AdrLine", "StrtNm", "TwnNm", "TwnLctnNm", "DstrctNm", "CtrySubDvsn", "BldgNm", "PstCd"}
LEET = str.maketrans({"0": "O", "1": "I", "3": "E", "4": "A", "5": "S", "7": "T", "8": "B", "@": "A", "$": "S"})


def normalize(text: str) -> str:
    """Upper-case, strip accents, keep letters/digits (any script) separated by single spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.upper().replace("'", "").replace("’", "")
    return re.sub(r"[^\w]+|_", " ", text).strip()


def clean_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw or {}
    sources = {key: bool((raw.get("sources") or {}).get(key, True)) for key in SOURCES}
    actions = {str(category)[:50]: action for category, action in (raw.get("actions") or {}).items()
               if action in ACTIONS}
    ignore = sorted({code.upper() for code in raw.get("ignore_countries") or []
                     if isinstance(code, str) and re.fullmatch(r"[A-Za-z]{2}", code.strip() or "")})
    try:
        threshold = int(raw.get("min_confidence", DEFAULT_SETTINGS["min_confidence"]))
    except (TypeError, ValueError):
        threshold = DEFAULT_SETTINGS["min_confidence"]
    return {
        "enabled": bool(raw.get("enabled", True)),
        "detect_bic_country": bool(raw.get("detect_bic_country", True)),
        "detect_message_countries": bool(raw.get("detect_message_countries", True)),
        "sources": sources,
        "min_confidence": max(40, min(95, threshold)),
        "actions": actions,
        "ignore_countries": ignore,
    }


def iban_valid(iban: str) -> bool:
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


def damerau_one(a: str, b: str) -> bool:
    """True when a and b differ by at most one edit (insert, delete, substitute, swap)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diff = [i for i in range(la) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    if la > lb:
        a, b = b, a
    i = j = 0
    skipped = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            j += 1
    return True


@dataclass
class Signal:
    iso2: str
    source: str            # BIC | STRUCTURED | IBAN | CURRENCY | NAME | CITY | FUZZY
    confidence: int
    field: str
    text: str
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"source": self.source, "confidence": self.confidence, "field": self.field,
                "text": self.text[:120], "detail": self.detail[:200]}


@dataclass
class Segment:
    """One piece of message text with its context."""
    field: str
    text: str
    kind: str = "text"      # name | address | text | account
    tag: str = ""


@dataclass
class CountryIndex:
    """Reference data compiled for fast matching."""
    risk: dict[str, dict[str, Any]]                       # iso2 -> risk_countries row
    country_names: dict[str, str]                         # iso2 -> display name (all known countries)
    iso3: dict[str, str]                                  # iso3 -> iso2
    phrases: dict[tuple[str, ...], list[tuple[str, str]]] = field(default_factory=dict)  # tokens -> [(iso2, kind)]
    fuzzy_words: dict[str, str] = field(default_factory=dict)                            # single word alias -> iso2
    joined: set[str] = field(default_factory=set)                                        # every alias with spaces removed
    max_tokens: int = 1
    built_at: float = field(default_factory=time.time)
    alias_count: int = 0
    city_count: int = 0

    def known(self, iso2: str) -> bool:
        return iso2 in self.country_names or iso2 in self.risk

    def name(self, iso2: str) -> str:
        row = self.risk.get(iso2)
        return (row or {}).get("country_name") or self.country_names.get(iso2) or iso2


def build_index(risk_rows: Iterable[dict[str, Any]], known_countries: dict[str, str] | None = None,
                custom_aliases: Iterable[dict[str, Any]] = (), unique_cities: dict[str, str] | None = None) -> CountryIndex:
    risk = {}
    for row in risk_rows:
        iso2 = str(row.get("iso_alpha2") or "").strip().upper()
        if re.fullmatch(r"[A-Z]{2}", iso2):
            risk[iso2] = dict(row)
    names = {code.upper(): name for code, name in (known_countries or {}).items() if re.fullmatch(r"[A-Za-z]{2}", code or "")}
    iso3 = {str(row.get("iso_alpha3") or "").strip().upper(): iso2 for iso2, row in risk.items() if row.get("iso_alpha3")}
    index = CountryIndex(risk=risk, country_names=names, iso3=iso3)

    def add(phrase: str, iso2: str, kind: str) -> None:
        tokens = tuple(normalize(phrase).split())
        if not tokens or iso2 not in risk:
            return
        entries = index.phrases.setdefault(tokens, [])
        if (iso2, kind) not in entries:
            entries.append((iso2, kind))
            index.alias_count += 1
        index.max_tokens = max(index.max_tokens, len(tokens))
        word = "".join(tokens)
        index.joined.add(word)
        if kind in ("NAME", "DEMONYM") and len(word) >= 7 and word.isalpha() and word.isascii():
            index.fuzzy_words.setdefault(word, iso2)

    for iso2, row in risk.items():
        official = str(row.get("country_name") or "")
        add(official, iso2, "NAME")
        # "Democratic People's Republic of Korea (DPRK)" -> also "DPRK" and the name without it.
        for inner in re.findall(r"\(([^)]+)\)", official):
            add(inner, iso2, "NAME")
        add(re.sub(r"\([^)]*\)", " ", official), iso2, "NAME")
        if names.get(iso2):
            add(names[iso2], iso2, "NAME")
        for kind, values in BUILTIN_ALIASES.get(iso2, {}).items():
            for value in values:
                add(value, iso2, kind)
    for alias in custom_aliases:
        iso2 = str(alias.get("iso_alpha2") or "").upper()
        if alias.get("is_active", True):
            add(str(alias.get("alias") or ""), iso2, str(alias.get("alias_type") or "NAME").upper())
    # Cities from the BIC directory, only when unique to one country and not a common word.
    taken = set(index.phrases)
    for city, iso2 in (unique_cities or {}).items():
        tokens = tuple(normalize(city).split())
        if (iso2 in risk and tokens and tokens not in taken and len("".join(tokens)) >= 5
                and not (set(tokens) & CITY_STOPWORDS)):
            add(city, iso2, "CITY")
            index.city_count += 1
    return index


# ── Message parsing ──────────────────────────────────────────────────────────

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def mx_segments(raw: str) -> tuple[list[Segment], list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (text segments, BICs, country codes, currencies) from an ISO 20022 message."""
    segments: list[Segment] = []
    bics: list[tuple[str, str]] = []
    codes: list[tuple[str, str]] = []
    currencies: list[tuple[str, str]] = []
    try:
        root = ElementTree.fromstring(raw.strip().encode("utf-8"))
    except ElementTree.ParseError:
        return [Segment("XML", raw)], bics, codes, currencies

    def walk(element, path: list[str]) -> None:
        name = _local(element.tag)
        here = path + [name]
        where = "/".join(here[-3:])
        ccy = element.attrib.get("Ccy")
        if ccy:
            currencies.append((where, ccy.upper()))
        value = (element.text or "").strip()
        if value:
            if name in MX_BIC_ELEMENTS:
                bics.append((where, value.upper()))
            elif name in MX_COUNTRY_ELEMENTS:
                codes.append((where, value.upper()))
            elif name == "IBAN":
                segments.append(Segment(where, value, "account", name))
            elif name == "Nm":
                segments.append(Segment(where, value, "name", name))
            elif name in MX_ADDRESS_ELEMENTS:
                segments.append(Segment(where, value, "address", name))
            elif not re.fullmatch(r"[\d\s.,:+\-TZ]+", value):
                segments.append(Segment(where, value, "text", name))
        for child in element:
            walk(child, here)

    walk(root, [])
    return segments, bics, codes, currencies


PARTY_TAGS = {"50", "59", "52", "53", "54", "55", "56", "57", "58", "51", "82", "83", "84", "85", "86", "87", "88"}


def mt_segments(raw: str) -> tuple[list[Segment], list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
    segments: list[Segment] = []
    bics: list[tuple[str, str]] = []
    codes: list[tuple[str, str]] = []
    currencies: list[tuple[str, str]] = []

    # Header addresses: block 1 (own LT), block 2 (receiver for input, sender for output).
    block1 = re.search(r"\{1:F\d{2}([A-Z0-9]{8})[A-Z0-9]([A-Z0-9]{3})", raw, re.IGNORECASE)
    if block1:
        bics.append(("Block 1", (block1.group(1) + block1.group(2)).upper()))
    block2_in = re.search(r"\{2:I\d{3}([A-Z0-9]{8}(?:[A-Z0-9]{3}|[A-Z0-9]{4})?)(?=[SUN]|\})", raw, re.IGNORECASE)
    block2_out = re.search(r"\{2:O\d{3}\d{4}\d{6}([A-Z0-9]{8})[A-Z0-9]([A-Z0-9]{3})", raw, re.IGNORECASE)
    if block2_in:
        bics.append(("Block 2 receiver", block2_in.group(1).upper()))
    elif block2_out:
        bics.append(("Block 2 sender", (block2_out.group(1) + block2_out.group(2)).upper()))

    body = raw
    start = raw.find("{4:")
    if start >= 0:
        body = raw[start + 3:]
        end = body.rfind("-}")
        body = body[:end] if end >= 0 else body
    matches = list(re.finditer(r"^:(\d{2}[A-Z]?):", body, re.MULTILINE))
    for i, match in enumerate(matches):
        tag = match.group(1)
        value = body[match.end(): matches[i + 1].start() if i + 1 < len(matches) else len(body)].strip("\r\n")
        lines = [line.strip() for line in value.replace("\r", "").split("\n") if line.strip()]
        base = tag[:2]
        if tag in CCY_AMOUNT_TAGS and lines:
            offset = CCY_AMOUNT_TAGS[tag]
            ccy = lines[0][offset:offset + 3]
            if re.fullmatch(r"[A-Z]{3}", ccy):
                currencies.append((f":{tag}:", ccy))
        if tag == "77B":
            for line in lines:
                for code in REG_REPORT_RE.findall(line):
                    codes.append((":77B:", code))
        if tag == "95P":                   # MT5xx party: ":95P::DEAG//BANKDEFFXXX"
            for found in re.findall(r"//([A-Za-z0-9]{8,11})\b", value):
                bics.append((f":{tag}:", found.upper()))
            continue
        if tag == "72":                    # /INS/ codeword with a BIC: "/INS/BANKDEFF"
            for found in re.findall(r"/INS/([A-Za-z0-9]{8,11})\b", value):
                if BIC_RE.match(found.upper()):
                    bics.append((f":{tag}:", found.upper()))
        named = False
        for n, line in enumerate(lines):
            where = f":{tag}:"
            if base in PARTY_TAGS and tag[-1:] in ("A", "G"):
                # Option A / G: an optional "/account" line, then the BIC. Any other line here is a
                # malformed BIC and is kept, so it is reported as UNRESOLVED instead of being skipped.
                candidate = re.sub(r"\s", "", line).upper()
                if not candidate.startswith("/"):
                    bics.append((where, candidate))
                    continue
            if tag in ("50F", "59F"):
                party = PARTY_ID_RE.match(line)
                coded = STRUCTURED_LINE_RE.match(line)
                if party:
                    codes.append((where, party.group(1)))
                if coded:
                    codes.append((where, coded.group(1)))
                    rest = line.split("/", 2)[2] if line.count("/") >= 2 else ""
                    if rest:
                        segments.append(Segment(where, rest, "name" if line.startswith("1/") else "address", tag))
                    continue
            if line.startswith("/") and base in PARTY_TAGS:
                segments.append(Segment(where, line, "account", tag))
                continue
            if line.startswith("/"):
                # Codeword lines (:72: /REC/..., :70: /INV/...): screen the text after the code.
                line = re.sub(r"^/[A-Z0-9]{1,8}/", "", line).strip("/ ") or line
            if base in PARTY_TAGS:
                kind = "name" if not named else "address"
                named = True
            else:
                kind = "text"
            segments.append(Segment(where, line, kind, tag))
    return segments, bics, codes, currencies


# ── Detection ────────────────────────────────────────────────────────────────

class CountryCheckError(RuntimeError):
    """The country of a BIC could not be checked (e.g. the BIC directory could not be read).
    The pipeline treats this as 'country check could not run' and holds the message."""


def normalize_bic(value: Any, header_address: bool = False) -> str | None:
    """Canonical BIC: upper case, no spaces, 8 or 11 characters; None when it is not a valid BIC.
    A 12-character header address (BIC8 + terminal + branch) becomes the 11-character BIC."""
    cleaned = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    if header_address and len(cleaned) == 12:
        cleaned = cleaned[:8] + cleaned[-3:]
    return cleaned if len(cleaned) in (8, 11) and BIC_RE.match(cleaned) else None


def _valid_country(code: str | None, index: CountryIndex) -> bool:
    if not code or not re.fullmatch(r"[A-Z]{2}", code):
        return False
    from .iso_countries import lookup_code
    return index.known(code) or lookup_code(code) == code


def resolve_bic(where: str, value: Any, index: CountryIndex, lookup: Callable[[str], dict | None] | None,
                header_address: bool = False) -> dict[str, Any]:
    """Country of one BIC, in this order:

    1. the bank file loaded in the database (the institution's country, as a code);
    2. when the BIC is not in the bank file: the country code in the BIC itself (characters 5-6);
    3. otherwise UNRESOLVED (never treated as 'not high risk').

    The record says which source was used and whether the bank file and the BIC code disagree.
    A failing lookup raises CountryCheckError, so the message is held rather than passed."""
    bic = normalize_bic(value, header_address)
    record: dict[str, Any] = {"field": where, "bic": bic or str(value or "").strip()[:20], "status": "", "country": None,
                              "source": None, "bic_country": None, "file_country": None, "conflict": False,
                              "institution_name": "", "city": "", "in_directory": False}
    if not bic:
        record["status"] = "INVALID"
        return record
    record["bic_country"] = bic[4:6]
    detail = None
    if lookup is not None:
        try:
            detail = lookup(bic)
        except Exception as exc:
            raise CountryCheckError(f"BIC directory lookup failed for {bic} ({type(exc).__name__})") from exc
    if detail:
        directory_bic = normalize_bic(detail.get("full_bic")) or bic
        file_country = str(detail.get("file_country") or "").upper() or code_for_name(detail.get("country_name")) \
            or str(detail.get("iso_country") or "").upper() or None
        record.update(status="FOUND" if directory_bic == bic else "FOUND_BY_BIC8", in_directory=True,
                      institution_name=detail.get("institution_name") or "", city=detail.get("city") or "",
                      file_country=file_country)
        if _valid_country(file_country, index):
            record.update(country=file_country, source="BIC_FILE",
                          conflict=bool(record["bic_country"] and file_country != record["bic_country"]))
            return record
    else:
        record["status"] = "NOT_IN_DIRECTORY"
    if _valid_country(record["bic_country"], index):
        record.update(country=record["bic_country"], source="BIC_CODE")
    return record


# Country names in the bank file that the ISO table does not know (data, not code): config/country_name_aliases.json
_NAME_ALIASES: dict[str, str] | None = None


def name_aliases() -> dict[str, str]:
    global _NAME_ALIASES
    if _NAME_ALIASES is None:
        import json
        from .config import CONFIG_DIR
        try:
            raw = json.loads((CONFIG_DIR / "country_name_aliases.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        _NAME_ALIASES = {normalize(name): str(code).upper() for name, code in (raw.get("names") or {}).items()
                         if re.fullmatch(r"[A-Za-z]{2}", str(code))}
    return _NAME_ALIASES


def code_for_name(name: Any) -> str | None:
    """ISO alpha-2 for a country name (ISO table, then config aliases); None when unknown."""
    if not name:
        return None
    from .iso_countries import lookup_code
    return lookup_code(str(name)) or name_aliases().get(normalize(str(name)))


def _bic_signals(bics: list[tuple[str, str]], index: CountryIndex, lookup: Callable[[str], dict | None] | None) -> tuple[list[Signal], list[dict[str, Any]]]:
    signals: list[Signal] = []
    resolved: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for where, value in bics:
        record = resolve_bic(where, value, index, lookup, header_address=where.startswith("Block"))
        key = record["bic"] if record["status"] != "INVALID" else f"{where}|{record['bic']}"
        if key in seen:                       # the same BIC in several fields: one decision, all fields listed
            seen[key]["fields"].append(where)
            continue
        record["fields"] = [where]
        seen[key] = record
        resolved.append(record)
        bic, bank, city = record["bic"], record["institution_name"], record["city"]
        text = bic + (f" · {bank}" if bank else "")
        if record["country"]:
            how = "BIC file" if record["source"] == "BIC_FILE" else "BIC code (not in the BIC file)"
            signals.append(Signal(record["country"], "BIC", 100 if record["source"] == "BIC_FILE" else 95, where, text,
                                  f"BIC country {record['country']} from the {how}" + (f", {city}" if city else "")))
        if record["conflict"] and _valid_country(record["bic_country"], index):
            # The bank file and the BIC code disagree: check both countries (a miss is worse than a false alert).
            signals.append(Signal(record["bic_country"], "BIC", 95, where, text,
                                  f"BIC code says {record['bic_country']}, the BIC file says {record['file_country']}"))
    return signals, resolved


def _text_signals(segments: list[Segment], index: CountryIndex, sources: dict[str, bool]) -> list[Signal]:
    signals: list[Signal] = []
    use_names = sources.get("country_names", True)
    use_cities = sources.get("cities", True)
    use_fuzzy = sources.get("fuzzy", True)
    for segment in segments:
        if segment.kind == "account":
            continue
        raw_tokens = normalize(segment.text).split()
        if not raw_tokens:
            continue
        variants = [(raw_tokens, False)]
        if use_fuzzy:
            # "I R A N" / "I.R.A.N" -> IRAN ; "1RAN" / "N0RTH" -> IRAN / NORTH
            collapsed: list[str] = []
            run: list[str] = []
            for token in raw_tokens + [""]:
                if len(token) == 1 and token.isalpha():
                    run.append(token)
                    continue
                if len(run) >= 3:
                    collapsed.append("".join(run))
                else:
                    collapsed.extend(run)
                run = []
                if token:
                    collapsed.append(token.translate(LEET) if re.search(r"[A-Z]", token) and re.search(r"[\d@$]", token) else token)
            if collapsed != raw_tokens:
                variants.append((collapsed, True))
        found_here: set[tuple[str, str]] = set()
        for tokens, disguised in variants:
            i = 0
            while i < len(tokens):
                matched = 0
                for size in range(min(index.max_tokens, len(tokens) - i), 0, -1):
                    entries = index.phrases.get(tuple(tokens[i:i + size]))
                    if not entries:
                        continue
                    phrase = " ".join(tokens[i:i + size])
                    for iso2, kind in entries:
                        if kind == "CITY" and not use_cities:
                            continue
                        if kind != "CITY" and not use_names:
                            continue
                        single = size == 1
                        ambiguous = single and (phrase in AMBIGUOUS_WORDS or len(phrase) <= 3)
                        if segment.kind == "name" and ambiguous:
                            continue  # "OMAR KHALED", "MICHAEL JORDAN": a person, not a country
                        if kind == "CITY":
                            confidence = 70 if segment.kind in ("address", "name") else 55
                        elif kind == "DEMONYM":
                            confidence = 75
                        elif kind == "CODE":
                            confidence = 70
                        else:
                            confidence = 92 if size > 1 else 85
                        if ambiguous:
                            confidence -= 20
                        if disguised:
                            confidence = min(confidence, 80)
                        key = (iso2, phrase)
                        if key in found_here:
                            continue
                        found_here.add(key)
                        source = "FUZZY" if disguised else ("CITY" if kind == "CITY" else "NAME")
                        label = {"CITY": "city", "DEMONYM": "nationality", "CODE": "code"}.get(kind, "country name")
                        signals.append(Signal(iso2, source, confidence, segment.field, segment.text,
                                              f"{'disguised ' if disguised else ''}{label} \"{phrase}\""))
                    matched = size
                    break
                i += matched or 1
            # Trailing ISO code at the end of an address line: "TEHRAN IR", "DAMASCUS SYR".
            if not disguised and segment.kind == "address" and sources.get("structured_codes", True) and len(tokens) >= 2:
                last = tokens[-1]
                iso2 = last if len(last) == 2 and last in index.risk else index.iso3.get(last) if len(last) == 3 else None
                if iso2 and (iso2, last) not in found_here:
                    found_here.add((iso2, last))
                    # A bare 2-letter word is weak on its own ("HR DEPT", "N A"); it needs a second signal.
                    signals.append(Signal(iso2, "STRUCTURED", 60 if len(last) == 2 else 70, segment.field, segment.text,
                                          f"country code \"{last}\" ending an address line"))
        if use_fuzzy:
            for token in raw_tokens:
                if len(token) < 7 or not token.isalpha() or token in index.fuzzy_words:
                    continue
                if token in index.joined:
                    continue
                for word, iso2 in index.fuzzy_words.items():
                    if word[0] == token[0] and abs(len(word) - len(token)) <= 1 and damerau_one(word, token):
                        if (iso2, token) not in found_here:
                            found_here.add((iso2, token))
                            signals.append(Signal(iso2, "FUZZY", 72, segment.field, segment.text,
                                                  f"\"{token}\" looks like \"{word}\""))
                        break
    return signals


def combine(confidences: Iterable[int]) -> int:
    remaining = 1.0
    for value in confidences:
        remaining *= 1 - max(0, min(100, value)) / 100
    return round((1 - remaining) * 100)


def action_for(row: dict[str, Any], settings: dict[str, Any]) -> str:
    category = str(row.get("risk_category") or "")
    action = (settings.get("actions") or {}).get(category)
    return action if action in ACTIONS else LEVEL_ACTION.get(str(row.get("risk_level") or "").upper(), "FLAG")


def detect_countries(raw_message: str, index: CountryIndex, settings: dict[str, Any] | None = None,
                     bic_lookup: Callable[[str], dict | None] | None = None) -> dict[str, Any]:
    """Run local country detection on one message and return a report."""
    settings = clean_settings(settings)
    started = time.perf_counter()
    base = {"enabled": settings["enabled"], "hits": [], "countries": [], "bics": [], "action": None,
            "headline": "", "min_confidence": settings["min_confidence"]}
    if not settings["enabled"] or not raw_message or not raw_message.strip():
        return {**base, "elapsed_ms": 0}

    is_mx = raw_message.lstrip().startswith("<")
    segments, bics, codes, currencies = (mx_segments if is_mx else mt_segments)(raw_message)
    sources = settings["sources"]
    signals: list[Signal] = []
    resolved: list[dict[str, Any]] = []
    if settings["detect_bic_country"]:
        bic_signals, resolved = _bic_signals(bics, index, bic_lookup)
        signals += bic_signals
    if settings["detect_message_countries"]:
        if sources.get("structured_codes"):
            for where, code in codes:
                code = code.strip().upper()
                iso2 = code if len(code) == 2 else index.iso3.get(code)
                if iso2 and index.known(iso2):
                    signals.append(Signal(iso2, "STRUCTURED", 98 if is_mx else 95, where, code, f"country code {code}"))
        if sources.get("iban"):
            for segment in segments:
                account = segment.kind == "account"
                # Account lines may be printed in groups ("IR82 0540 ..."); elsewhere only a
                # single token counts, so an address like "NO 12 VALI ASR" is never an IBAN.
                text = re.sub(r"\s", "", segment.text.upper()) if account else segment.text.upper()
                for match in IBAN_RE.finditer(text):
                    iso2 = match.group(1)
                    if not index.known(iso2):
                        continue
                    iban = "".join(match.groups())
                    valid = iban_valid(iban)
                    if not valid and not account:
                        continue
                    signals.append(Signal(iso2, "IBAN", 98 if valid else 60, segment.field, iban,
                                          f"IBAN registered in {iso2}" + ("" if valid else " (check digits do not verify)")))
        if sources.get("currency"):
            for where, ccy in currencies:
                iso2 = ccy[:2]
                if ccy not in NON_COUNTRY_CURRENCIES and not ccy.startswith("X") and index.known(iso2):
                    signals.append(Signal(iso2, "CURRENCY", 85, where, ccy, f"currency {ccy} is issued by {iso2}"))
        signals += _text_signals(segments, index, sources)

    by_country: dict[str, list[Signal]] = {}
    for signal in signals:
        by_country.setdefault(signal.iso2, []).append(signal)
    ignore = set(settings["ignore_countries"])
    countries = []
    for iso2, items in by_country.items():
        # One signal per (source, text) so a repeated name does not inflate the score.
        unique: dict[tuple[str, str], Signal] = {}
        for item in items:
            key = (item.source, normalize(item.text))
            if key not in unique or unique[key].confidence < item.confidence:
                unique[key] = item
        kept = sorted(unique.values(), key=lambda s: -s.confidence)
        confidence = combine(s.confidence for s in kept)
        row = index.risk.get(iso2)
        entry = {
            "iso2": iso2, "country": index.name(iso2), "confidence": confidence,
            "on_list": bool(row), "ignored": iso2 in ignore,
            "risk_category": (row or {}).get("risk_category"), "risk_level": (row or {}).get("risk_level"),
            "sources": sorted({s.source for s in kept}),
            "signals": [s.as_dict() for s in kept],
        }
        entry["is_hit"] = bool(row) and iso2 not in ignore and confidence >= settings["min_confidence"]
        entry["action"] = action_for(row, settings) if entry["is_hit"] else None
        countries.append(entry)
    countries.sort(key=lambda c: (-int(c["is_hit"]), -ACTION_RANK[c["action"]], -c["confidence"], c["country"]))
    hits = [c for c in countries if c["is_hit"]]
    action = max((c["action"] for c in hits), key=lambda a: ACTION_RANK[a], default=None)

    # One decision per BIC (audit trail): HIT, EXCLUDED, CLEAR or UNRESOLVED.
    by_iso = {c["iso2"]: c for c in countries}
    for record in resolved:
        checked = [code for code in (record["country"], record["bic_country"] if record["conflict"] else None) if code]
        entries = [by_iso[code] for code in checked if code in by_iso]
        listed = [entry for entry in entries if entry["on_list"]]
        record["on_list"] = bool(listed)
        record["risk_category"] = listed[0]["risk_category"] if listed else None
        record["risk_level"] = listed[0]["risk_level"] if listed else None
        if not record["country"]:
            record["decision"] = "UNRESOLVED"
        elif any(entry["is_hit"] for entry in listed):
            record["decision"] = "HIT"
        elif listed and all(entry["ignored"] for entry in listed):
            record["decision"] = "EXCLUDED"
        else:
            record["decision"] = "CLEAR"
    unresolved = [record for record in resolved if record["decision"] == "UNRESOLVED"]
    if unresolved and ACTION_RANK[action] < ACTION_RANK["FLAG"]:
        action = "FLAG"                          # an unknown country is never treated as 'not high risk'

    headline = ""
    if hits:
        top = hits[0]
        how = {"BIC": "bank BIC", "STRUCTURED": "country code", "IBAN": "IBAN", "CURRENCY": "currency",
               "NAME": "country name", "CITY": "city", "FUZZY": "disguised name"}
        headline = (f"{top['country']} ({top['risk_category']}) via {how.get(top['signals'][0]['source'], 'text')}"
                    + (f" and {len(hits) - 1} more" if len(hits) > 1 else ""))
    if unresolved:
        note = "BIC country unresolved: " + ", ".join(dict.fromkeys(record["bic"] or "?" for record in unresolved))
        headline = f"{headline}; {note}" if headline else note
    return {**base, "hits": hits, "countries": countries, "bics": resolved, "action": action,
            "unresolved_bics": list(dict.fromkeys(record["bic"] for record in unresolved)),
            "headline": headline, "signal_count": len(signals), "message_family": "MX" if is_mx else "MT",
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1)}


def brief(report: dict[str, Any] | None) -> dict[str, Any] | None:
    """Small version stored with the SFTP history record."""
    if not report or not report.get("enabled"):
        return None
    return {"action": report.get("action"), "headline": report.get("headline"),
            "hits": [{key: hit[key] for key in ("iso2", "country", "risk_category", "confidence", "action", "sources")}
                     for hit in report.get("hits", [])],
            "bics": [{key: record.get(key) for key in ("bic", "fields", "status", "country", "source", "bic_country",
                                                       "file_country", "conflict", "decision", "risk_category")}
                     for record in report.get("bics", [])],
            "unresolved_bics": report.get("unresolved_bics", [])}
