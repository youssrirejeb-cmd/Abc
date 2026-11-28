"""Téléchargement des historiques de cours (Yahoo Finance via yfinance).

Pour chaque ticker on conserve :
  * close     : cours ajusté des splits (cours « réel » d'aujourd'hui)
  * adj_close : cours ajusté des splits ET des dividendes (rendement total)
  * split     : ratio de split du jour (0 si aucun)
  * dividend  : dividende du jour
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

import pandas as pd

from ..storage import Storage

log = logging.getLogger("scanner.prices")


def _normalize(raw: pd.DataFrame) -> pd.DataFrame | None:
    if raw is None or raw.empty or "Close" not in raw:
        return None
    df = pd.DataFrame({
        "close": raw["Close"],
        "adj_close": raw["Adj Close"] if "Adj Close" in raw else raw["Close"],
        "split": raw["Stock Splits"] if "Stock Splits" in raw else 0.0,
        "dividend": raw["Dividends"] if "Dividends" in raw else 0.0,
        "volume": raw["Volume"] if "Volume" in raw else 0.0,
    })
    df = df[df["close"].notna() & (df["close"] > 0)]
    if df.empty:
        return None
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index).tz_localize(None) if getattr(df.index, "tz", None)
                                else pd.to_datetime(df.index)).normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df["adj_close"] = df["adj_close"].fillna(df["close"])
    df[["split", "dividend", "volume"]] = df[["split", "dividend", "volume"]].fillna(0.0)
    return df


def download_batch(tickers: list[str], retries: int = 3) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    pending = list(tickers)
    for attempt in range(retries):
        if not pending:
            break
        try:
            raw = yf.download(pending, period="max", auto_adjust=False, actions=True, progress=False,
                              group_by="ticker", threads=True, timeout=30)
        except Exception as exc:  # noqa: BLE001 - yfinance lève des exceptions variées
            log.warning("Échec du téléchargement d'un lot (%s), tentative %d", exc, attempt + 1)
            time.sleep(5 * (attempt + 1))
            continue
        got = []
        for t in pending:
            try:
                sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
            except KeyError:
                continue
            df = _normalize(sub.dropna(how="all"))
            if df is not None and len(df) > 5:
                out[t] = df
                got.append(t)
        pending = [t for t in pending if t not in got]
        if pending and attempt < retries - 1:
            # Les échecs partiels sont souvent dus à la limite de débit Yahoo.
            time.sleep(3 * (attempt + 1))
    return out


def update_prices(store: Storage, tickers: list[str], batch_size: int = 80, refresh_days: float = 1,
                  progress=None, force: bool = False) -> dict[str, int]:
    """Met à jour les historiques de prix. Retourne des statistiques."""
    meta = store.price_meta().set_index("ticker") if not force else pd.DataFrame()
    cutoff = datetime.now(timezone.utc) - timedelta(days=refresh_days)
    todo = []
    for t in tickers:
        if not force and t in meta.index:
            try:
                fetched = datetime.fromisoformat(meta.loc[t, "fetched_at"])
                if fetched > cutoff:
                    continue
            except (TypeError, ValueError):
                pass
        todo.append(t)
    stats = {"requested": len(tickers), "downloaded": 0, "failed": 0, "skipped": len(tickers) - len(todo)}
    for i in range(0, len(todo), batch_size):
        batch = todo[i:i + batch_size]
        res = download_batch(batch)
        for t, df in res.items():
            store.save_prices(t, df)
        stats["downloaded"] += len(res)
        stats["failed"] += len(batch) - len(res)
        if progress:
            progress(min(i + batch_size, len(todo)), len(todo), f"Prix : {stats['downloaded']} téléchargés")
    log.info("Prix : %s", stats)
    return stats


def unadjusted_close(df: pd.DataFrame) -> pd.Series:
    """Reconstruit le cours non ajusté des splits (cours réellement coté à l'époque).

    close(t) est ajusté de tous les splits postérieurs à t ; on multiplie par le
    produit des ratios de split postérieurs.
    """
    s = df["split"].where(df["split"] > 0, 1.0)
    # facteur(t) = produit des splits strictement après t
    rev_cum = s[::-1].cumprod()[::-1]
    factor = rev_cum.shift(-1).fillna(1.0)
    return df["close"] * factor
