"""Which sanctions authorities (UN, OFAC, EU, UK) have a programme for a country.

Read from official sources that allow automated access:

    EU and UN   EU Sanctions Map API (www.sanctionsmap.eu/api/v1/regime): every regime with the
                country's ISO code and who adopted it (EU, UN, or UN and EU). The EU carries
                over every UN Security Council regime, so this also gives the UN ones.
    OFAC        ofac.treasury.gov "Sanctions Programs and Country Information": the programme
                names, which carry the country name ("Iran Sanctions", "Burma-Related ...").
    UK          GOV.UK "UK sanctions regimes" collection (official JSON content API), group
                "Regimes listed by country".

Only country programmes count: thematic ones (counter-terrorism, cyber, human rights ...)
name no country. Used to fill ``sanctions_regime`` of countries already on the risk list;
it never adds countries.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime
from typing import Any, Callable

from . import iso_countries

AUTHORITIES = ("UN", "OFAC", "EU", "UK")
EU_MAP_API = "https://www.sanctionsmap.eu/api/v1/regime"
OFAC_PROGRAMS = "https://ofac.treasury.gov/sanctions-programs-and-country-information"
UK_REGIMES_API = "https://www.gov.uk/api/content/government/collections/uk-sanctions-regimes-under-the-sanctions-act"
SOURCES = {"UN": EU_MAP_API, "EU": EU_MAP_API, "OFAC": OFAC_PROGRAMS, "UK": UK_REGIMES_API}

Fetch = Callable[[str, str], bytes]          # (url, accept) -> body


class ProgramsError(ValueError):
    """A source could not be read; the message is for the run log."""


def _add(found: dict[str, list[str]], code: str, name: str) -> None:
    """Add a programme name once (names differing only in case count as one)."""
    names = found.setdefault(code, [])
    if name and name.lower() not in {n.lower() for n in names}:
        names.append(name)


def _countries_in(title: str, exclude: tuple[str, ...] = ()) -> list[str]:
    return [code for code, _ in iso_countries.find_in_text(title) if code not in exclude]


def _json(body: bytes, what: str) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        raise ProgramsError(f"{what} did not answer with JSON.") from None


def _data(value: Any) -> Any:
    return value.get("data") if isinstance(value, dict) and "data" in value else value


def read_eu_map(body: bytes) -> dict[str, dict[str, list[str]]]:
    """{"EU": {iso2: [regimes]}, "UN": {...}} from the EU Sanctions Map API."""
    regimes = _data(_json(body, "The EU Sanctions Map"))
    if not isinstance(regimes, list) or not regimes:
        raise ProgramsError("The EU Sanctions Map returned no regimes.")
    out: dict[str, dict[str, list[str]]] = {"EU": {}, "UN": {}}
    for regime in regimes:
        if not isinstance(regime, dict) or regime.get("type") != 0 or regime.get("special"):
            continue          # type 1 = thematic; special = e.g. the blocking statute against US sanctions
        country = _data(regime.get("country")) or {}
        code = str(country.get("code") or "").upper()
        if code not in iso_countries.COUNTRIES:
            continue
        adopted = str((_data(regime.get("adopted_by")) or {}).get("title") or "").upper()
        name = re.sub(r"\s+", " ", str(regime.get("specification") or country.get("title") or code)).strip()
        name = re.sub(r"(?i)^restrictive measures (imposed )?(in view of|with respect to|against|in respect of)\s*",
                      "", name)[:160] or str(country.get("title") or code)
        name = name[:1].upper() + name[1:]
        for authority in ("EU", "UN"):
            if authority in adopted.replace("AND", " ").split():
                _add(out[authority], code, name)
    if not out["EU"]:
        raise ProgramsError("The EU Sanctions Map answer had no country regimes.")
    return out


def read_ofac(body: bytes) -> dict[str, list[str]]:
    """{iso2: [programmes]} from the OFAC programme page (country-named programmes only)."""
    page = body.decode("utf-8", "ignore")
    found: dict[str, list[str]] = {}
    for label in re.findall(r'(?is)<a[^>]+href="/sanctions-programs-and-country-information/[^"#?]+"[^>]*>(.*?)</a>', page):
        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", label))).strip()
        if not title or len(title) > 160:
            continue
        # "Foreign Interference in a United States Election" names the issuer, not a target.
        for code in _countries_in(title, exclude=("US",)):
            _add(found, code, title)
    if not found:
        raise ProgramsError("No country programmes were found on the OFAC page; it may have changed.")
    return found


def read_uk(body: bytes) -> dict[str, list[str]]:
    """{iso2: [regimes]} from the GOV.UK collection's "Regimes listed by country" group."""
    item = _json(body, "GOV.UK")
    groups = (item.get("details") or {}).get("collection_groups") or []
    group = next((g for g in groups if "by country" in str(g.get("title") or "").lower()), None)
    if group is None:
        raise ProgramsError("GOV.UK no longer lists UK sanctions regimes by country; nothing was changed.")
    documents = {d.get("content_id"): d for d in (item.get("links") or {}).get("documents") or []}
    found: dict[str, list[str]] = {}
    for content_id in group.get("documents") or []:
        title = str((documents.get(content_id) or {}).get("title") or "")
        regime = re.split(r"(?i)\s*(?:sanctions)?\s*:\s*(?:guidance|list of designations)", title)[0].strip()
        regime = re.sub(r"(?i)^(UK |Republic of )", "", regime).strip() or title
        for code in _countries_in(title, exclude=("GB",)):
            _add(found, code, regime)
    if not found:
        raise ProgramsError("The GOV.UK list of UK sanctions regimes had no countries.")
    return found


def collect(fetch: Fetch) -> dict[str, Any]:
    """Programmes by authority: {"programs": {authority: {iso2: [names]}}, "errors": {...}, "checked_at"}.

    An authority whose source failed is missing from ``programs`` and listed in ``errors``.
    """
    programs: dict[str, dict[str, list[str]]] = {}
    errors: dict[str, str] = {}

    def attempt(names: tuple[str, ...], run: Callable[[], Any]) -> None:
        try:
            result = run()
        except ProgramsError as exc:
            for name in names:
                errors[name] = str(exc)
            return
        except Exception as exc:              # network errors arrive as the caller's own error type
            for name in names:
                errors[name] = str(exc)[:300] or type(exc).__name__
            return
        if len(names) == 1:
            programs[names[0]] = result
        else:
            programs.update(result)

    attempt(("EU", "UN"), lambda: read_eu_map(fetch(EU_MAP_API, "application/json")))
    attempt(("OFAC",), lambda: read_ofac(fetch(OFAC_PROGRAMS, "text/html")))
    attempt(("UK",), lambda: read_uk(fetch(UK_REGIMES_API, "application/json")))
    return {"programs": programs, "errors": errors,
            "checked_at": datetime.now().astimezone().isoformat(timespec="seconds")}


def regimes_for(iso2: str, programs: dict[str, dict[str, list[str]]]) -> dict[str, list[str]]:
    """{authority: [programmes]} for one country, in the order UN, OFAC, EU, UK."""
    return {a: programs[a][iso2] for a in AUTHORITIES if a in programs and programs[a].get(iso2)}


def merged_regimes(iso2: str, collected: dict[str, Any], previous: dict[str, list[str]] | None) -> dict[str, list[str]]:
    """This run's programmes; an authority that could not be read keeps what it had before."""
    current = regimes_for(iso2, collected["programs"])
    for authority, names in (previous or {}).items():
        if authority in collected["errors"] and authority not in current and names:
            current[authority] = names
    return {a: current[a] for a in AUTHORITIES if a in current}


def regime_text(regimes: dict[str, list[str]]) -> str | None:
    """The short form shown on the card: "UN, OFAC, EU, UK"."""
    return ", ".join(a for a in AUTHORITIES if regimes.get(a)) or None
