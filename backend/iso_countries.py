"""ISO 3166-1 countries (alpha-2, alpha-3, numeric, English name) and the other names
lists use for them (FATF, UN, OFAC, EU ...). Used to turn a downloaded list into codes.
"""
from __future__ import annotations

import re
import unicodedata

# alpha-2, alpha-3, numeric, name, other names ("|"-separated)
_DATA = """
AF|AFG|004|Afghanistan|
AX|ALA|248|Aland Islands|Åland Islands
AL|ALB|008|Albania|
DZ|DZA|012|Algeria|
AS|ASM|016|American Samoa|
AD|AND|020|Andorra|
AO|AGO|024|Angola|
AI|AIA|660|Anguilla|
AQ|ATA|010|Antarctica|
AG|ATG|028|Antigua and Barbuda|Antigua & Barbuda
AR|ARG|032|Argentina|
AM|ARM|051|Armenia|
AW|ABW|533|Aruba|
AU|AUS|036|Australia|
AT|AUT|040|Austria|
AZ|AZE|031|Azerbaijan|
BS|BHS|044|Bahamas|The Bahamas|Bahamas, The
BH|BHR|048|Bahrain|
BD|BGD|050|Bangladesh|
BB|BRB|052|Barbados|
BY|BLR|112|Belarus|
BE|BEL|056|Belgium|
BZ|BLZ|084|Belize|
BJ|BEN|204|Benin|
BM|BMU|060|Bermuda|
BT|BTN|064|Bhutan|
BO|BOL|068|Bolivia|Plurinational State of Bolivia|Bolivia (Plurinational State of)
BQ|BES|535|Bonaire, Sint Eustatius and Saba|Caribbean Netherlands
BA|BIH|070|Bosnia and Herzegovina|Bosnia & Herzegovina|Bosnia
BW|BWA|072|Botswana|
BV|BVT|074|Bouvet Island|
BR|BRA|076|Brazil|
IO|IOT|086|British Indian Ocean Territory|
BN|BRN|096|Brunei Darussalam|Brunei
BG|BGR|100|Bulgaria|
BF|BFA|854|Burkina Faso|
BI|BDI|108|Burundi|
CV|CPV|132|Cabo Verde|Cape Verde
KH|KHM|116|Cambodia|
CM|CMR|120|Cameroon|
CA|CAN|124|Canada|
KY|CYM|136|Cayman Islands|
CF|CAF|140|Central African Republic|
TD|TCD|148|Chad|
CL|CHL|152|Chile|
CN|CHN|156|China|People's Republic of China
CX|CXR|162|Christmas Island|
CC|CCK|166|Cocos (Keeling) Islands|Cocos Islands
CO|COL|170|Colombia|
KM|COM|174|Comoros|
CG|COG|178|Congo|Republic of the Congo|Republic of Congo|Congo-Brazzaville|Congo, Republic of the
CD|COD|180|Democratic Republic of the Congo|DR Congo|DRC|Congo, Democratic Republic|Congo, Democratic Republic of the|Congo, The Democratic Republic of the|Democratic Republic of Congo|Congo-Kinshasa
CK|COK|184|Cook Islands|
CR|CRI|188|Costa Rica|
CI|CIV|384|Cote d'Ivoire|Côte d'Ivoire|Ivory Coast
HR|HRV|191|Croatia|
CU|CUB|192|Cuba|
CW|CUW|531|Curacao|Curaçao
CY|CYP|196|Cyprus|
CZ|CZE|203|Czechia|Czech Republic
DK|DNK|208|Denmark|
DJ|DJI|262|Djibouti|
DM|DMA|212|Dominica|
DO|DOM|214|Dominican Republic|
EC|ECU|218|Ecuador|
EG|EGY|818|Egypt|
SV|SLV|222|El Salvador|
GQ|GNQ|226|Equatorial Guinea|
ER|ERI|232|Eritrea|
EE|EST|233|Estonia|
SZ|SWZ|748|Eswatini|Swaziland
ET|ETH|231|Ethiopia|
FK|FLK|238|Falkland Islands|Falkland Islands (Malvinas)
FO|FRO|234|Faroe Islands|
FJ|FJI|242|Fiji|
FI|FIN|246|Finland|
FR|FRA|250|France|
GF|GUF|254|French Guiana|
PF|PYF|258|French Polynesia|
TF|ATF|260|French Southern Territories|
GA|GAB|266|Gabon|
GM|GMB|270|Gambia|The Gambia|Gambia, The
GE|GEO|268|Georgia|
DE|DEU|276|Germany|
GH|GHA|288|Ghana|
GI|GIB|292|Gibraltar|
GR|GRC|300|Greece|
GL|GRL|304|Greenland|
GD|GRD|308|Grenada|
GP|GLP|312|Guadeloupe|
GU|GUM|316|Guam|
GT|GTM|320|Guatemala|
GG|GGY|831|Guernsey|
GN|GIN|324|Guinea|
GW|GNB|624|Guinea-Bissau|Guinea Bissau
GY|GUY|328|Guyana|
HT|HTI|332|Haiti|
HM|HMD|334|Heard Island and McDonald Islands|
VA|VAT|336|Holy See|Vatican|Vatican City
HN|HND|340|Honduras|
HK|HKG|344|Hong Kong|Hong Kong, China|Hong Kong SAR
HU|HUN|348|Hungary|
IS|ISL|352|Iceland|
IN|IND|356|India|
ID|IDN|360|Indonesia|
IR|IRN|364|Iran|Islamic Republic of Iran|Iran (Islamic Republic of)|Iran, Islamic Republic of
IQ|IRQ|368|Iraq|
IE|IRL|372|Ireland|
IM|IMN|833|Isle of Man|
IL|ISR|376|Israel|
IT|ITA|380|Italy|
JM|JAM|388|Jamaica|
JP|JPN|392|Japan|
JE|JEY|832|Jersey|
JO|JOR|400|Jordan|
KZ|KAZ|398|Kazakhstan|
KE|KEN|404|Kenya|
KI|KIR|296|Kiribati|
KP|PRK|408|Democratic People's Republic of Korea|DPRK|North Korea|Korea, Democratic People's Republic of|Korea (Democratic People's Republic of)|Korea, North
KR|KOR|410|Republic of Korea|South Korea|Korea, Republic of|Korea (Republic of)|Korea, South
XK|XKX|   |Kosovo|
KW|KWT|414|Kuwait|
KG|KGZ|417|Kyrgyzstan|Kyrgyz Republic
LA|LAO|418|Lao People's Democratic Republic|Laos|Lao PDR
LV|LVA|428|Latvia|
LB|LBN|422|Lebanon|
LS|LSO|426|Lesotho|
LR|LBR|430|Liberia|
LY|LBY|434|Libya|
LI|LIE|438|Liechtenstein|
LT|LTU|440|Lithuania|
LU|LUX|442|Luxembourg|
MO|MAC|446|Macao|Macau|Macao, China
MG|MDG|450|Madagascar|
MW|MWI|454|Malawi|
MY|MYS|458|Malaysia|
MV|MDV|462|Maldives|
ML|MLI|466|Mali|
MT|MLT|470|Malta|
MH|MHL|584|Marshall Islands|
MQ|MTQ|474|Martinique|
MR|MRT|478|Mauritania|
MU|MUS|480|Mauritius|
YT|MYT|175|Mayotte|
MX|MEX|484|Mexico|
FM|FSM|583|Micronesia|Federated States of Micronesia|Micronesia (Federated States of)
MD|MDA|498|Moldova|Republic of Moldova|Moldova, Republic of
MC|MCO|492|Monaco|
MN|MNG|496|Mongolia|
ME|MNE|499|Montenegro|
MS|MSR|500|Montserrat|
MA|MAR|504|Morocco|
MZ|MOZ|508|Mozambique|
MM|MMR|104|Myanmar|Burma
NA|NAM|516|Namibia|
NR|NRU|520|Nauru|
NP|NPL|524|Nepal|
NL|NLD|528|Netherlands|The Netherlands|Holland
NC|NCL|540|New Caledonia|
NZ|NZL|554|New Zealand|
NI|NIC|558|Nicaragua|
NE|NER|562|Niger|
NG|NGA|566|Nigeria|
NU|NIU|570|Niue|
NF|NFK|574|Norfolk Island|
MK|MKD|807|North Macedonia|Macedonia|Republic of North Macedonia
MP|MNP|580|Northern Mariana Islands|
NO|NOR|578|Norway|
OM|OMN|512|Oman|
PK|PAK|586|Pakistan|
PW|PLW|585|Palau|
PS|PSE|275|Palestine|State of Palestine|Palestinian Territory|Palestine, State of
PA|PAN|591|Panama|
PG|PNG|598|Papua New Guinea|
PY|PRY|600|Paraguay|
PE|PER|604|Peru|
PH|PHL|608|Philippines|The Philippines
PN|PCN|612|Pitcairn|Pitcairn Islands
PL|POL|616|Poland|
PT|PRT|620|Portugal|
PR|PRI|630|Puerto Rico|
QA|QAT|634|Qatar|
RE|REU|638|Reunion|Réunion
RO|ROU|642|Romania|
RU|RUS|643|Russian Federation|Russia
RW|RWA|646|Rwanda|
BL|BLM|652|Saint Barthelemy|Saint Barthélemy
SH|SHN|654|Saint Helena, Ascension and Tristan da Cunha|Saint Helena
KN|KNA|659|Saint Kitts and Nevis|St Kitts and Nevis|St. Kitts and Nevis
LC|LCA|662|Saint Lucia|St Lucia|St. Lucia
MF|MAF|663|Saint Martin (French part)|Saint Martin
PM|SPM|666|Saint Pierre and Miquelon|
VC|VCT|670|Saint Vincent and the Grenadines|St Vincent and the Grenadines|St. Vincent and the Grenadines
WS|WSM|882|Samoa|
SM|SMR|674|San Marino|
ST|STP|678|Sao Tome and Principe|São Tomé and Príncipe
SA|SAU|682|Saudi Arabia|
SN|SEN|686|Senegal|
RS|SRB|688|Serbia|
SC|SYC|690|Seychelles|
SL|SLE|694|Sierra Leone|
SG|SGP|702|Singapore|
SX|SXM|534|Sint Maarten (Dutch part)|Sint Maarten
SK|SVK|703|Slovakia|Slovak Republic
SI|SVN|705|Slovenia|
SB|SLB|090|Solomon Islands|
SO|SOM|706|Somalia|
ZA|ZAF|710|South Africa|
GS|SGS|239|South Georgia and the South Sandwich Islands|
SS|SSD|728|South Sudan|
ES|ESP|724|Spain|
LK|LKA|144|Sri Lanka|
SD|SDN|729|Sudan|
SR|SUR|740|Suriname|Surinam
SJ|SJM|744|Svalbard and Jan Mayen|
SE|SWE|752|Sweden|
CH|CHE|756|Switzerland|
SY|SYR|760|Syrian Arab Republic|Syria
TW|TWN|158|Taiwan|Chinese Taipei|Taiwan, Province of China
TJ|TJK|762|Tajikistan|
TZ|TZA|834|Tanzania|United Republic of Tanzania|Tanzania, United Republic of
TH|THA|764|Thailand|
TL|TLS|626|Timor-Leste|East Timor
TG|TGO|768|Togo|
TK|TKL|772|Tokelau|
TO|TON|776|Tonga|
TT|TTO|780|Trinidad and Tobago|Trinidad & Tobago
TN|TUN|788|Tunisia|
TR|TUR|792|Turkiye|Türkiye|Turkey|Republic of Türkiye
TM|TKM|795|Turkmenistan|
TC|TCA|796|Turks and Caicos Islands|
TV|TUV|798|Tuvalu|
UG|UGA|800|Uganda|
UA|UKR|804|Ukraine|
AE|ARE|784|United Arab Emirates|UAE
GB|GBR|826|United Kingdom|United Kingdom of Great Britain and Northern Ireland|Great Britain|UK
US|USA|840|United States|United States of America|USA
UM|UMI|581|United States Minor Outlying Islands|
UY|URY|858|Uruguay|
UZ|UZB|860|Uzbekistan|
VU|VUT|548|Vanuatu|
VE|VEN|862|Venezuela|Bolivarian Republic of Venezuela|Venezuela (Bolivarian Republic of)|Venezuela, Bolivarian Republic of
VN|VNM|704|Viet Nam|Vietnam
VG|VGB|092|British Virgin Islands|Virgin Islands (British)|Virgin Islands, British
VI|VIR|850|United States Virgin Islands|Virgin Islands (U.S.)|US Virgin Islands
WF|WLF|876|Wallis and Futuna|
EH|ESH|732|Western Sahara|
YE|YEM|887|Yemen|
ZM|ZMB|894|Zambia|
ZW|ZWE|716|Zimbabwe|
"""


def normalize(value: str) -> str:
    """Upper case, accents removed, punctuation as spaces: "Côte d'Ivoire" -> "COTE D IVOIRE"."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("&", " AND ").replace("’", "'")
    text = re.sub(r"[^A-Za-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip().upper()


COUNTRIES: dict[str, dict[str, object]] = {}
for _line in _DATA.strip().splitlines():
    _parts = [part.strip() for part in _line.split("|")]
    _alpha2, _alpha3, _numeric, _name = _parts[:4]
    COUNTRIES[_alpha2] = {"iso_alpha2": _alpha2, "iso_alpha3": _alpha3, "country_code_numeric": _numeric or None,
                          "name": _name, "names": [_name] + [p for p in _parts[4:] if p]}

ALPHA3 = {row["iso_alpha3"]: code for code, row in COUNTRIES.items()}

# Normalised name -> alpha-2 (every name and alternative name).
NAMES: dict[str, str] = {}
for _code, _row in COUNTRIES.items():
    for _alias in _row["names"]:
        NAMES.setdefault(normalize(_alias), _code)


def lookup_code(value: str) -> str | None:
    """An alpha-2 or alpha-3 code, or a country name, to the alpha-2 code."""
    text = str(value or "").strip().upper()
    if re.fullmatch(r"[A-Z]{2}", text) and text in COUNTRIES:
        return text
    if re.fullmatch(r"[A-Z]{3}", text) and text in ALPHA3:
        return ALPHA3[text]
    return NAMES.get(normalize(value))


def find_in_text(text: str, extra_names: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Every country named in a block of text: [(alpha-2, the text that matched)], in order.

    Longer names win ("Democratic Republic of the Congo" before "Congo", "Niger" never
    inside "Nigeria"), and each part of the text counts once.
    """
    names = {**NAMES, **{normalize(k): v for k, v in (extra_names or {}).items() if normalize(k)}}
    haystack = " " + normalize(text) + " "
    taken = [False] * len(haystack)
    found: list[tuple[int, str, str]] = []
    for alias in sorted(names, key=len, reverse=True):
        if len(alias) < 4 and alias not in {"UAE", "DRC"}:
            continue                     # 2-3 letter tokens are too noisy in free text
        needle = f" {alias} "
        start = haystack.find(needle)
        while start != -1:
            span = range(start + 1, start + 1 + len(alias))
            if not any(taken[i] for i in span):
                for i in span:
                    taken[i] = True
                found.append((start, names[alias], alias))
            start = haystack.find(needle, start + 1)
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for _, code, alias in sorted(found):
        if code not in seen:
            seen.add(code)
            out.append((code, alias))
    return out
