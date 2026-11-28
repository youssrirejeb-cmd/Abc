"""Étude historique : caractéristiques des grands gagnants AVANT leur envolée,
comparées à celles d'entreprises prometteuses qui ont échoué.

Pour éviter le biais du survivant, on ne compare pas seulement les sociétés
actuelles aux gagnants : on mesure leur distance aux deux groupes
(gagnants et échecs) et on retient l'écart. Les profils sont calculés
point-in-time (données disponibles à la date d'étude), thèmes sur
l'industrie uniquement.

Avertissement : la liste des gagnants est choisie a posteriori (biais
d'anticipation). C'est un outil de compréhension ; la validation réelle de la
méthode est le backtest, qui sélectionne sans connaître l'avenir.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .backtest import holding_return
from .pipeline import Context, analyze_company

FEATURES = ["gross_margin", "op_margin", "fcf_margin", "roic", "rnd_intensity", "revenue_cagr_3y",
            "revenue_growth_1y", "revenue_acceleration", "net_debt_ebitda", "ps", "pe", "ps_hist_pct",
            "implied_growth", "growth_gap", "dd_ath", "theme_tailwind", "shares_cagr_3y"]
# transformations pour comparer des grandeurs hétérogènes
TRANSFORM = {"ps": lambda v: math.log(max(v, 0.05)), "pe": lambda v: math.log(max(min(v, 200), 1)),
             "net_debt_ebitda": lambda v: max(-1, min(v, 8))}


def _vec(ft: dict) -> dict:
    out = {}
    for k in FEATURES:
        v = ft.get(k)
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if math.isnan(v):
            continue
        out[k] = TRANSFORM.get(k, lambda x: x)(v)
    return out


def study(ctx: Context) -> dict:
    hcfg = ctx.cfg.get("historical_study", {})
    comp = ctx.store.companies_df(active_only=False).set_index("ticker")
    rows = []
    for group, items in (("gagnant", hcfg.get("winners", {})), ("échec", hcfg.get("failures", {}))):
        for t, dates in items.items():
            if t not in comp.index:
                continue
            c = comp.loc[t].to_dict() | {"ticker": t, "summary": None}
            f = ctx.fundamentals(c, cache=True)
            px = ctx.prices(t, cache=True)
            if f is None or px is None:
                continue
            for d in dates:
                d64 = np.datetime64(d)
                a = analyze_company(ctx, c, d64, f=f, px=px)
                if not a:
                    continue
                ft = a["features"]
                fwd = {}
                for h in (3, 5):
                    r, _ = holding_return(px, d64, d64 + np.timedelta64(int(365.25 * h), "D"))
                    fwd[f"rendement_{h}ans"] = r
                rows.append({"groupe": group, "ticker": t, "date": d, **{k: ft.get(k) for k in FEATURES},
                             "market_cap": ft.get("market_cap"), **fwd, "_vec": _vec(ft)})
    df = pd.DataFrame(rows)
    profile = {}
    if not df.empty:
        for g in ("gagnant", "échec"):
            sub = df[df["groupe"] == g]
            profile[g] = {k: float(sub[k].dropna().median()) if sub[k].notna().any() else None for k in FEATURES}
    return {"rows": df.drop(columns=["_vec"], errors="ignore").to_dict("records") if not df.empty else [],
            "profile": profile, "_vectors": df[["groupe", "_vec"]].to_dict("records") if not df.empty else []}


def similarity(current: pd.DataFrame, st: dict) -> pd.DataFrame:
    """Score de ressemblance : proximité aux gagnants moins proximité aux échecs.

    `current` : DataFrame (ticker + colonnes FEATURES) des sociétés actuelles.
    Distance euclidienne sur variables standardisées (écart-type de l'univers).
    """
    vecs = st.get("_vectors") or []
    if current.empty or not vecs:
        return pd.DataFrame()
    cur = current.copy()
    for k, fn in TRANSFORM.items():
        if k in cur:
            cur[k] = cur[k].map(lambda v: fn(v) if pd.notna(v) else np.nan)
    cols = [k for k in FEATURES if k in cur]
    std = cur[cols].std().replace(0, np.nan)

    def dist(row, v):
        d, n = 0.0, 0
        for k in cols:
            a, b = row.get(k), v.get(k)
            if a is None or b is None or pd.isna(a) or pd.isna(std[k]):
                continue
            d += ((a - b) / std[k]) ** 2
            n += 1
        return math.sqrt(d / n) if n >= 6 else np.nan

    win = [v["_vec"] for v in vecs if v["groupe"] == "gagnant"]
    fail = [v["_vec"] for v in vecs if v["groupe"] == "échec"]
    out = []
    for _, r in cur.iterrows():
        rd = r.to_dict()
        dw = [dist(rd, v) for v in win]
        dfl = [dist(rd, v) for v in fail]
        dw = [x for x in dw if not np.isnan(x)]
        dfl = [x for x in dfl if not np.isnan(x)]
        if not dw:
            continue
        near_w = float(np.mean(sorted(dw)[:3]))
        near_f = float(np.mean(sorted(dfl)[:3])) if dfl else np.nan
        out.append({"ticker": r["ticker"], "distance_gagnants": near_w, "distance_echecs": near_f,
                    "ressemblance": (near_f - near_w) if not np.isnan(near_f) else -near_w})
    res = pd.DataFrame(out)
    if res.empty:
        return res
    res["ressemblance_pct"] = res["ressemblance"].rank(pct=True)
    return res.sort_values("ressemblance", ascending=False)
