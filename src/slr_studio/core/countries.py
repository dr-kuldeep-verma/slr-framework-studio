"""Which countries a free-text country field names.

An extraction records the country as the study gave it: "China (mainland)",
"China (Study 1); United States (Study 2)", "Not reported (Prolific panel)".
Compared as text those are three different places, so a link tested twice in
China would count as replicated in two countries. Anything that counts or
groups by country asks here first.
"""

from __future__ import annotations

import re
from functools import lru_cache

__all__ = ["countries_in"]

_NAMES = """Afghanistan|Albania|Algeria|Andorra|Angola|Argentina|Armenia|Australia|Austria|
Azerbaijan|Bahamas|Bahrain|Bangladesh|Barbados|Belarus|Belgium|Belize|Benin|Bhutan|Bolivia|
Bosnia and Herzegovina|Botswana|Brazil|Brunei|Bulgaria|Burkina Faso|Burundi|Cambodia|Cameroon|
Canada|Cape Verde|Central African Republic|Chad|Chile|China|Colombia|Comoros|Costa Rica|Croatia|
Cuba|Cyprus|Czechia|Democratic Republic of the Congo|Denmark|Djibouti|Dominica|Dominican Republic|
Ecuador|Egypt|El Salvador|Equatorial Guinea|Eritrea|Estonia|Eswatini|Ethiopia|Fiji|Finland|France|
Gabon|Gambia|Georgia|Germany|Ghana|Greece|Grenada|Guatemala|Guinea-Bissau|Guinea|Guyana|Haiti|
Honduras|Hong Kong|Hungary|Iceland|India|Indonesia|Iran|Iraq|Ireland|Israel|Italy|Ivory Coast|
Jamaica|Japan|Jordan|Kazakhstan|Kenya|Kiribati|Kosovo|Kuwait|Kyrgyzstan|Laos|Latvia|Lebanon|
Lesotho|Liberia|Libya|Liechtenstein|Lithuania|Luxembourg|Macau|Madagascar|Malawi|Malaysia|
Maldives|Mali|Malta|Mauritania|Mauritius|Mexico|Micronesia|Moldova|Monaco|Mongolia|Montenegro|
Morocco|Mozambique|Myanmar|Namibia|Nepal|Netherlands|New Zealand|Nicaragua|Nigeria|Niger|
North Korea|North Macedonia|Norway|Oman|Pakistan|Palestine|Panama|Papua New Guinea|Paraguay|Peru|
Philippines|Poland|Portugal|Puerto Rico|Qatar|Romania|Russia|Rwanda|Samoa|Saudi Arabia|Senegal|
Serbia|Seychelles|Sierra Leone|Singapore|Slovakia|Slovenia|Solomon Islands|Somalia|South Africa|
South Korea|South Sudan|Spain|Sri Lanka|Sudan|Suriname|Sweden|Switzerland|Syria|Taiwan|Tajikistan|
Tanzania|Thailand|Timor-Leste|Togo|Tonga|Trinidad and Tobago|Tunisia|Turkey|Turkmenistan|Uganda|
Ukraine|United Arab Emirates|United Kingdom|United States|Uruguay|Uzbekistan|Vanuatu|Venezuela|
Vietnam|Yemen|Zambia|Zimbabwe"""

_ALIASES = {
    "macau sar, china": "Macau", "macao sar, china": "Macau", "macao": "Macau",
    "hong kong sar, china": "Hong Kong", "hong kong, china": "Hong Kong",
    "taiwan, china": "Taiwan",
    "united states of america": "United States", "usa": "United States",
    "u.s.a.": "United States", "u.s.": "United States", "us": "United States",
    "uk": "United Kingdom", "u.k.": "United Kingdom", "great britain": "United Kingdom",
    "england": "United Kingdom", "scotland": "United Kingdom", "wales": "United Kingdom",
    "northern ireland": "United Kingdom",
    "türkiye": "Turkey", "turkiye": "Turkey", "korea": "South Korea",
    "republic of korea": "South Korea", "viet nam": "Vietnam", "uae": "United Arab Emirates",
    "czech republic": "Czechia", "the gambia": "Gambia", "côte d'ivoire": "Ivory Coast",
    "russian federation": "Russia", "burma": "Myanmar", "pr china": "China",
}
_KNOWN = {name.strip().casefold(): name.strip() for name in _NAMES.replace("\n", "").split("|")}
_KNOWN.update(_ALIASES)
#: Two-letter abbreviations are matched as written: "us" is also a word.
_CASED = {"us", "uk"}

_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(n) for n in sorted(_KNOWN, key=len, reverse=True))
    + r")(?!\w)",
    re.IGNORECASE,
)
_NOT_A_PLACE = re.compile(
    r"\s*(?:not\b|none\b|n/?a\b|unknown|unclear|unspecified|undisclosed|multi|mixed|various|"
    r"several|worldwide|global|international|online)",
    re.IGNORECASE,
)


@lru_cache(maxsize=4096)
def countries_in(text: str | None) -> tuple[str, ...]:
    """The countries *text* names, each once, in the order they appear.

    A field that opens by saying the country was not reported names none, even
    if it goes on to mention one. A short place name that is not on the list is
    kept as written, so nothing a study reported is silently dropped.
    """
    text = (text or "").strip()
    if not text or re.match(r"\s*(?:not\b|n/?a\b)", text, re.IGNORECASE):
        return ()
    found: list[str] = []
    for match in _PATTERN.finditer(text):
        raw = match.group(0)
        key = raw.casefold()
        if key in _CASED and not raw.isupper():
            continue
        name = _KNOWN[key]
        if name not in found:
            found.append(name)
    if found:
        return tuple(found)
    if len(text) <= 40 and not _NOT_A_PLACE.match(text):
        return (text,)
    return ()
