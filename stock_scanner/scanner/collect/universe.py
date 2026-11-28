"""Construction de l'univers de recherche.

Sources :
  * SEC EDGAR « company_tickers_exchange.json » : toutes les sociétés cotées
    aux États-Unis qui déposent des comptes à la SEC (dont les ADR étrangères).
  * Wikipédia : composition actuelle du S&P 500 et du Nasdaq-100 (marquage).
  * Configuration : tickers internationaux supplémentaires et cas d'échecs.
"""
from __future__ import annotations

import io
import logging
import re

import pandas as pd

from .http import HttpClient

log = logging.getLogger("scanner.universe")

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NDX_URLS = ["https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies", "https://en.wikipedia.org/wiki/Nasdaq-100"]
FRAMES_URL = "https://data.sec.gov/api/xbrl/frames/{tax}/{concept}/{unit}/{period}.json"

_COMMON_RE = re.compile(r"^[A-Z]{1,5}(-[A-Z])?$")
_SPAC_RE = re.compile(r"acquisition corp|capital acquisition|merger corp|blank check|spac\b", re.I)


def to_yahoo(t: str) -> str:
    return t.strip().upper().replace(".", "-")


def _wiki_tickers(http: HttpClient, url: str) -> list[str]:
    html = http.get_text(url)
    if not html:
        return []
    try:
        tables = pd.read_html(io.StringIO(html))
    except ValueError:
        return []
    best: list[str] = []
    for t in tables:
        cols = [str(c) for c in t.columns]
        for c in cols:
            if c.lower() in ("symbol", "ticker", "ticker symbol"):
                vals = [to_yahoo(str(v)) for v in t[c].dropna().tolist()]
                vals = [v for v in vals if _COMMON_RE.match(v)]
                if len(vals) > len(best):
                    best = vals
    return best


def fetch_index_members(http: HttpClient) -> dict[str, set[str]]:
    sp = set(_wiki_tickers(http, SP500_URL))
    ndx: set[str] = set()
    for u in NDX_URLS:  # la page Wikipédia a déjà changé d'emplacement : plusieurs sources
        ndx = set(_wiki_tickers(http, u))
        if len(ndx) >= 90:
            break
    log.info("Indices : %d membres S&P 500, %d membres Nasdaq-100", len(sp), len(ndx))
    return {"sp500": sp, "ndx": ndx}


def fetch_sec_listing(http: HttpClient) -> pd.DataFrame:
    j = http.get_json(SEC_TICKERS_URL)
    if not j:
        raise RuntimeError("Impossible de télécharger la liste des sociétés SEC")
    df = pd.DataFrame(j["data"], columns=j["fields"])
    df["ticker"] = df["ticker"].map(to_yahoo)
    df["rank"] = range(len(df))
    return df


def fetch_shares_frame(http: HttpClient) -> pd.Series:
    """Nombre d'actions (dei) pour toutes les sociétés en une seule requête (API frames)."""
    from datetime import date

    today = date.today()
    periods = []
    y, q = today.year, (today.month - 1) // 3 + 1
    for _ in range(6):
        q -= 1
        if q == 0:
            y, q = y - 1, 4
        periods.append(f"CY{y}Q{q}I")
    out: dict[int, float] = {}
    for p in reversed(periods):  # le plus récent écrase le plus ancien
        j = http.get_json(FRAMES_URL.format(tax="dei", concept="EntityCommonStockSharesOutstanding",
                                            unit="shares", period=p))
        if not j:
            continue
        for row in j.get("data", []):
            out[int(row["cik"])] = float(row["val"])
    return pd.Series(out, name="shares", dtype=float)


def build_universe(cfg: dict, http: HttpClient) -> pd.DataFrame:
    """Retourne le DataFrame des sociétés candidates (avant filtre de capitalisation)."""
    ucfg = cfg["universe"]
    sec = fetch_sec_listing(http)
    exchanges = set(ucfg.get("exchanges", []))
    if ucfg.get("include_otc"):
        exchanges.add("OTC")
    idx = fetch_index_members(http) if (ucfg.get("include_sp500") or ucfg.get("include_nasdaq100")) else {"sp500": set(), "ndx": set()}
    in_index = idx["sp500"] | idx["ndx"]
    failures = {to_yahoo(t) for t in ucfg.get("failure_tickers", [])}

    sec = sec[sec["exchange"].isin(exchanges) | sec["ticker"].isin(in_index | failures)]
    sec = sec[sec["ticker"].str.match(_COMMON_RE)]
    sec = sec[~sec["name"].fillna("").str.contains(_SPAC_RE)]
    # Une seule ligne par société (CIK) : priorité au ticker présent dans un indice,
    # puis à l'ordre SEC (classé par taille).
    sec["prio"] = (~sec["ticker"].isin(in_index | failures)).astype(int)
    sec = sec.sort_values(["prio", "rank"]).drop_duplicates("cik", keep="first").sort_values("rank")

    df = pd.DataFrame({
        "ticker": sec["ticker"],
        "cik": sec["cik"].astype(int),
        "name": sec["name"],
        "exchange": sec["exchange"],
        "source": "sec",
    })
    df["in_sp500"] = df["ticker"].isin(idx["sp500"]).astype(int)
    df["in_ndx"] = df["ticker"].isin(idx["ndx"]).astype(int)
    df["is_failure_case"] = df["ticker"].isin(failures).astype(int)

    extras = [to_yahoo(t) if not re.search(r"\.[A-Z]{1,3}$", t) else t.upper()
              for t in ucfg.get("extra_tickers", [])]
    extras = [t for t in extras if t not in set(df["ticker"])]
    if extras:
        ex = pd.DataFrame({"ticker": extras, "cik": None, "name": None, "exchange": "INTL", "source": "yahoo",
                           "in_sp500": 0, "in_ndx": 0, "is_failure_case": 0})
        df = pd.concat([df, ex], ignore_index=True)
    log.info("Univers brut : %d sociétés (%d avec comptes SEC, %d internationales)",
             len(df), (df.source == "sec").sum(), (df.source == "yahoo").sum())
    return df.reset_index(drop=True)
