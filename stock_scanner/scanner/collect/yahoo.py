"""Données Yahoo Finance : métadonnées (secteur, pays, description, PER forward…),
estimations des analystes, fondamentaux de repli pour les sociétés hors SEC,
et taux de change."""
from __future__ import annotations

import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import pandas as pd

from ..storage import Storage, now_iso
from .http import RateLimiter

log = logging.getLogger("scanner.yahoo")

INFO_KEYS = [
    "longName", "shortName", "sector", "industry", "country", "currency", "financialCurrency", "marketCap",
    "enterpriseValue", "forwardPE", "trailingPE", "priceToSalesTrailing12Months", "enterpriseToEbitda",
    "enterpriseToRevenue", "beta", "fullTimeEmployees", "recommendationMean", "recommendationKey",
    "numberOfAnalystOpinions", "targetMeanPrice", "targetHighPrice", "targetLowPrice", "revenueGrowth",
    "earningsGrowth", "grossMargins", "operatingMargins", "profitMargins", "returnOnEquity", "freeCashflow",
    "totalCash", "totalDebt", "sharesOutstanding", "heldPercentInsiders", "heldPercentInstitutions",
    "shortPercentOfFloat", "dividendYield", "website", "exchange", "quoteType", "currentPrice",
    "fiftyTwoWeekHigh", "fiftyTwoWeekLow",
]

_limiter = RateLimiter(3)


def _clean(v):
    if isinstance(v, str) and v.strip().lower() in ("infinity", "-infinity", "nan", "inf", "-inf", ""):
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def fetch_info(ticker: str, retries: int = 3) -> dict | None:
    import yfinance as yf

    for attempt in range(retries):
        _limiter.wait()
        try:
            info = yf.Ticker(ticker).info or {}
            if not info or (len(info) <= 2 and "trailingPegRatio" in info):
                return None
            return {k: _clean(info.get(k)) for k in INFO_KEYS} | {"summary": info.get("longBusinessSummary")}
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "404" in msg or "Not Found" in msg:
                return None
            time.sleep(2 ** attempt * 2)
    return None


def fetch_estimates(ticker: str) -> dict | None:
    """Estimations consensus : croissance CA/BPA à 1-2 ans, révisions de BPA."""
    import yfinance as yf

    _limiter.wait()
    out: dict = {}
    try:
        tk = yf.Ticker(ticker)
        rev = tk.revenue_estimate
        if isinstance(rev, pd.DataFrame) and not rev.empty:
            for p in ("0y", "+1y"):
                if p in rev.index:
                    out[f"rev_growth_{p}"] = _clean(float(rev.loc[p, "growth"])) if pd.notna(rev.loc[p, "growth"]) else None
                    out[f"rev_avg_{p}"] = _clean(float(rev.loc[p, "avg"])) if pd.notna(rev.loc[p, "avg"]) else None
        trend = tk.eps_trend
        if isinstance(trend, pd.DataFrame) and not trend.empty and "+1y" in trend.index:
            cur, old = trend.loc["+1y", "current"], trend.loc["+1y", "90daysAgo"]
            if pd.notna(cur) and pd.notna(old) and old not in (0,):
                out["eps_revision_90d"] = _clean(float(cur / old - 1)) if old > 0 else None
            out["eps_next_year"] = _clean(float(cur)) if pd.notna(cur) else None
        ge = tk.growth_estimates
        if isinstance(ge, pd.DataFrame) and not ge.empty and "LTG" in ge.index:
            v = ge.loc["LTG", "stockTrend"]
            out["eps_ltg"] = _clean(float(v)) if pd.notna(v) else None
    except Exception as exc:  # noqa: BLE001
        log.debug("Estimations %s indisponibles : %s", ticker, exc)
    return out or None


def update_info(store: Storage, tickers: list[str], refresh_days: float = 7, threads: int = 3,
                progress=None) -> dict[str, int]:
    cdf = store.companies_df(active_only=False).set_index("ticker")
    cutoff = datetime.now(timezone.utc) - timedelta(days=refresh_days)
    todo = []
    for t in tickers:
        upd = cdf["info_updated"].get(t) if "info_updated" in cdf else None
        if upd:
            try:
                if datetime.fromisoformat(upd) > cutoff:
                    continue
            except (TypeError, ValueError):
                pass
        todo.append(t)
    stats = {"requested": len(tickers), "downloaded": 0, "failed": 0, "skipped": len(tickers) - len(todo)}
    done = 0
    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = {ex.submit(fetch_info, t): t for t in todo}
        for fut in as_completed(futs):
            t = futs[fut]
            done += 1
            info = None
            try:
                info = fut.result()
            except Exception:  # noqa: BLE001
                pass
            if info:
                rec = {
                    "ticker": t,
                    "sector": info.get("sector"),
                    "industry": info.get("industry"),
                    "country": info.get("country"),
                    "currency": info.get("currency"),
                    "summary": info.pop("summary", None),
                    "info_json": json.dumps(info),
                    "info_updated": now_iso(),
                }
                if info.get("marketCap"):
                    rec["est_market_cap"] = info["marketCap"]
                if t not in cdf.index or pd.isna(cdf.at[t, "name"]) or not cdf.at[t, "name"]:
                    rec["name"] = info.get("longName") or info.get("shortName")
                store.upsert_companies([rec])
                stats["downloaded"] += 1
            else:
                stats["failed"] += 1
            if progress and (done % 20 == 0 or done == len(todo)):
                progress(done, len(todo), f"Infos Yahoo : {stats['downloaded']} récupérées")
    log.info("Infos Yahoo : %s", stats)
    return stats


def update_estimates(store: Storage, tickers: list[str], threads: int = 3, progress=None) -> int:
    done = 0
    n = 0
    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = {ex.submit(fetch_estimates, t): t for t in tickers}
        for fut in as_completed(futs):
            t = futs[fut]
            done += 1
            try:
                est = fut.result()
            except Exception:  # noqa: BLE001
                est = None
            if est:
                store.kv_set(f"estimates:{t}", est | {"fetched_at": now_iso()})
                n += 1
            if progress and (done % 20 == 0 or done == len(tickers)):
                progress(done, len(tickers), f"Estimations analystes : {n}")
    return n


# ------------------------------------------------------------------------
# Fondamentaux de repli (sociétés sans comptes SEC) — même format compact
# ------------------------------------------------------------------------
_YF_MAP = {
    "income": {
        "revenue": ["Total Revenue", "Operating Revenue"],
        "cost_of_revenue": ["Cost Of Revenue", "Reconciled Cost Of Revenue"],
        "gross_profit": ["Gross Profit"],
        "operating_income": ["Operating Income", "Total Operating Income As Reported"],
        "net_income": ["Net Income Common Stockholders", "Net Income"],
        "pretax_income": ["Pretax Income"],
        "income_tax": ["Tax Provision"],
        "eps_diluted": ["Diluted EPS"],
        "rnd": ["Research And Development"],
        "interest_expense": ["Interest Expense", "Interest Expense Non Operating"],
        "dna": ["Reconciled Depreciation"],
        "shares_diluted": ["Diluted Average Shares"],
    },
    "cashflow": {
        "ocf": ["Operating Cash Flow"],
        "capex": ["Capital Expenditure", "Purchase Of PPE"],
        "sbc": ["Stock Based Compensation"],
        "dividends_paid": ["Cash Dividends Paid"],
        "buybacks": ["Repurchase Of Capital Stock"],
    },
    "balance": {
        "cash": ["Cash And Cash Equivalents"],
        "short_investments": ["Other Short Term Investments"],
        "lt_debt_noncurrent": ["Long Term Debt"],
        "lt_debt_current": ["Current Debt"],
        "equity": ["Stockholders Equity", "Common Stock Equity"],
        "assets": ["Total Assets"],
        "liabilities": ["Total Liabilities Net Minority Interest"],
        "current_assets": ["Current Assets"],
        "current_liabilities": ["Current Liabilities"],
        "goodwill": ["Goodwill"],
        "shares_out": ["Ordinary Shares Number", "Share Issued"],
    },
}


def fetch_yahoo_fundamentals(ticker: str) -> dict | None:
    """Convertit les états financiers Yahoo (4-5 ans) au format compact SEC.
    Date de publication supposée : fin d'exercice + 75 jours (hypothèse prudente)."""
    import yfinance as yf

    _limiter.wait()
    try:
        tk = yf.Ticker(ticker)
        stmts = {"income": tk.income_stmt, "cashflow": tk.cashflow, "balance": tk.balance_sheet}
        currency = (tk.info or {}).get("financialCurrency") or "USD"
    except Exception as exc:  # noqa: BLE001
        log.warning("Fondamentaux Yahoo %s indisponibles : %s", ticker, exc)
        return None
    facts: dict[str, list] = {}
    for kind, mapping in _YF_MAP.items():
        df = stmts.get(kind)
        if not isinstance(df, pd.DataFrame) or df.empty:
            continue
        for std, rows in mapping.items():
            for prio, row in enumerate(rows):
                if row not in df.index:
                    continue
                for col, val in df.loc[row].items():
                    if pd.isna(val):
                        continue
                    end = pd.Timestamp(col)
                    start = (end - pd.Timedelta(days=364)).date().isoformat() if kind != "balance" else None
                    filed = (end + pd.Timedelta(days=75)).date().isoformat()
                    v = float(val)
                    if std == "capex":
                        v = abs(v)
                    if std in ("dividends_paid", "buybacks"):
                        v = abs(v)
                    unit = "shares" if std.startswith("shares") else (f"{currency}/shares" if std == "eps_diluted" else currency)
                    facts.setdefault(std, []).append([start, end.date().isoformat(), v, "10-K", filed, "FY", unit, prio])
    if not facts:
        return None
    return {"entity": ticker, "currency": currency, "facts": facts, "source": "yahoo"}


def update_yahoo_fundamentals(store: Storage, tickers: list[str], refresh_days: float = 30) -> int:
    meta = store.fundamentals_meta().set_index("key")
    cutoff = datetime.now(timezone.utc) - timedelta(days=refresh_days)
    n = 0
    for t in tickers:
        key = f"YF:{t}"
        if key in meta.index:
            try:
                if datetime.fromisoformat(meta.loc[key, "fetched_at"]) > cutoff:
                    continue
            except (TypeError, ValueError):
                pass
        payload = fetch_yahoo_fundamentals(t)
        if payload:
            store.save_fundamentals(key, payload, payload["currency"])
            n += 1
    return n


# ------------------------------------------------------------------------
# Taux de change (conversion des comptes en devises étrangères en USD)
# ------------------------------------------------------------------------
def update_fx(store: Storage, currencies: set[str]) -> None:
    import yfinance as yf

    for cur in sorted(c for c in currencies if c and c != "USD"):
        key = f"FX:{cur}"
        try:
            raw = yf.download(f"{cur}USD=X", period="max", auto_adjust=False, progress=False)
        except Exception:  # noqa: BLE001
            continue
        if raw is None or raw.empty:
            continue
        close = raw["Close"]
        if isinstance(close, pd.DataFrame):
            close = close.iloc[:, 0]
        close = close.dropna()
        df = pd.DataFrame({"close": close, "adj_close": close, "split": 0.0, "dividend": 0.0, "volume": 0.0})
        df.index = pd.to_datetime(df.index).tz_localize(None) if getattr(df.index, "tz", None) else pd.to_datetime(df.index)
        store.save_prices(key, df)


class FxConverter:
    """Convertit un montant d'une devise vers l'USD à une date donnée."""

    def __init__(self, store: Storage):
        self.store = store
        self._cache: dict[str, pd.Series | None] = {}

    def rate(self, cur: str | None, date) -> float | None:
        if not cur or cur == "USD":
            return 1.0
        if cur == "GBp":  # pence
            r = self.rate("GBP", date)
            return r / 100 if r else None
        if cur not in self._cache:
            df = self.store.load_prices(f"FX:{cur}")
            self._cache[cur] = df["close"] if df is not None else None
        s = self._cache[cur]
        if s is None or s.empty:
            return None
        ts = pd.Timestamp(date)
        i = s.index.searchsorted(ts, side="right") - 1
        return float(s.iloc[max(i, 0)])
