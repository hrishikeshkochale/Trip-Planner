"""Exchange rates (Frankfurter, European Central Bank reference rates, no key).

Frankfurter covers about 30 major currencies. For a destination whose currency is
not among them, the planner shows prices in the traveller's home currency only.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..http import Http, ProviderError

URL = "https://api.frankfurter.dev/v1/latest"

# Main currency for countries whose currency Frankfurter publishes.
EURO = ("AT BE HR CY EE FI FR DE GR IE IT LV LT LU MT NL PT SK SI ES BG AD MC SM VA ME XK "
        "GP MQ GF RE YT PM BL MF").split()
COUNTRY_CURRENCY = {c: "EUR" for c in EURO} | {
    "US": "USD", "PR": "USD", "GU": "USD", "VI": "USD", "EC": "USD", "SV": "USD", "PA": "USD", "TL": "USD",
    "GB": "GBP", "IM": "GBP", "JE": "GBP", "GG": "GBP", "AU": "AUD", "NZ": "NZD", "CA": "CAD",
    "CH": "CHF", "LI": "CHF", "JP": "JPY", "CN": "CNY", "HK": "HKD", "IN": "INR", "ID": "IDR",
    "IL": "ILS", "IS": "ISK", "KR": "KRW", "MX": "MXN", "MY": "MYR", "NO": "NOK", "SJ": "NOK",
    "PH": "PHP", "PL": "PLN", "RO": "RON", "SE": "SEK", "SG": "SGD", "TH": "THB", "TR": "TRY",
    "ZA": "ZAR", "BR": "BRL", "CZ": "CZK", "DK": "DKK", "GL": "DKK", "FO": "DKK", "HU": "HUF",
}


def currency_for(country_code: str) -> str | None:
    return COUNTRY_CURRENCY.get(country_code.upper())


@dataclass
class Rates:
    base: str
    date: str
    rates: dict[str, float]

    def convert(self, amount: float, src: str, dst: str) -> float:
        src, dst = src.upper(), dst.upper()
        if src == dst:
            return amount
        table = {self.base: 1.0, **self.rates}
        if src not in table or dst not in table:
            missing = src if src not in table else dst
            raise ProviderError(f"No exchange rate for {missing}")
        return amount / table[src] * table[dst]

    def supports(self, code: str) -> bool:
        return code.upper() == self.base or code.upper() in self.rates


def latest(http: Http, base: str = "USD") -> Rates:
    data = http.get_json(URL, {"base": base.upper()}, ttl=12 * 3600)
    if "rates" not in data:
        raise ProviderError(f"Exchange rates for {base} are unavailable")
    return Rates(data.get("base", base.upper()), data.get("date", ""), {k: float(v) for k, v in data["rates"].items()})
