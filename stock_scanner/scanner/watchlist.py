"""Module 10 : watchlist (liste de suivi) avec note de conviction personnelle.

La conviction (1 à 5, 3 = neutre) est prise en compte dans l'analyse via un
« score personnalisé » = score global + (conviction − 3) x N points
(N configurable, `scoring.conviction_points_per_level`). Le score global
objectif n'est jamais modifié : les deux sont affichés côte à côte.
"""
from __future__ import annotations

import pandas as pd

from .storage import Storage, now_iso


def clamp_conviction(c) -> int:
    try:
        return max(1, min(5, int(c)))
    except (TypeError, ValueError):
        return 3


def personal_score(global_score: float | None, conviction: int | None, cfg: dict) -> float | None:
    if global_score is None:
        return None
    pts = cfg.get("scoring", {}).get("conviction_points_per_level", 4)
    c = clamp_conviction(conviction if conviction is not None else 3)
    return round(max(0.0, min(100.0, global_score + (c - 3) * pts)), 1)


def add(store: Storage, ticker: str, note: str = "", target_price: float | None = None,
        conviction: int = 3, score: float | None = None, price: float | None = None,
        alert_score_below: float | None = None, alert_score_above: float | None = None) -> None:
    store.execute(
        "INSERT INTO watchlist(ticker, added_at, note, target_price, conviction, added_score, added_price, "
        "alert_score_below, alert_score_above) VALUES(?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(ticker) DO UPDATE SET note=excluded.note, target_price=excluded.target_price, "
        "conviction=excluded.conviction, alert_score_below=excluded.alert_score_below, "
        "alert_score_above=excluded.alert_score_above",
        (ticker.upper(), now_iso(), note, target_price, clamp_conviction(conviction), score, price,
         alert_score_below, alert_score_above),
    )


def update(store: Storage, ticker: str, **fields) -> None:
    allowed = {"note", "target_price", "conviction", "alert_score_below", "alert_score_above"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if "conviction" in sets:
        sets["conviction"] = clamp_conviction(sets["conviction"])
    if not sets:
        return
    store.execute(f"UPDATE watchlist SET {', '.join(f'{k}=?' for k in sets)} WHERE ticker=?",
                  (*sets.values(), ticker.upper()))


def remove(store: Storage, ticker: str) -> None:
    store.execute("DELETE FROM watchlist WHERE ticker=?", (ticker.upper(),))


def convictions(store: Storage) -> dict[str, int]:
    return {r["ticker"]: clamp_conviction(r["conviction"]) for r in store.query("SELECT ticker, conviction FROM watchlist")}


def get_df(store: Storage) -> pd.DataFrame:
    wl = store.query_df("SELECT * FROM watchlist ORDER BY conviction DESC, added_at DESC")
    if wl.empty:
        return wl
    sc = store.scores_df()
    if not sc.empty:
        wl = wl.merge(sc[["ticker", "name", "sector", "global_score", "personal_score", "profiles", "risk_level",
                          "price", "drawdown", "potential_label"]], on="ticker", how="left")
        wl["perf_depuis_ajout"] = wl["price"] / wl["added_price"] - 1
    return wl
