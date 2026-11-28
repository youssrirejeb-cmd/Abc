"""Simulation d'investissement programmé (« chaque année je mets X € »).

Chaque année, à la date de sélection du backtest, on investit un montant fixe,
réparti à parts égales entre les N premières sociétés choisies par le scanner
ce jour-là, et on CONSERVE les lignes jusqu'à aujourd'hui (pas de revente).
Comparaison : le même montant, aux mêmes dates, placé dans un indice.

* Rendement total (dividendes réinvestis, splits ajustés).
* Conversion en euros au taux EUR/USD de chaque date (achat et aujourd'hui),
  pour refléter ce que vit un investisseur en euros.
* Sociétés radiées : même règle prudente que le backtest.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .backtest import holding_return, load_backtest
from .pipeline import Context


def _fx_usd_per_eur(ctx: Context, d) -> float | None:
    """Dollars pour 1 euro à la date d (série EURUSD de Yahoo)."""
    r = ctx.fx.rate("EUR", str(d)[:10])
    return r


def simulate(ctx: Context, backtest_id: int, amount: float = 1000.0, top_n: int = 10, start_year: int | None = None,
             end_year: int | None = None, currency: str = "EUR", benchmarks: dict | None = None) -> dict:
    res = load_backtest(ctx, backtest_id)
    if not res:
        raise ValueError(f"Backtest {backtest_id} introuvable")
    picks = pd.DataFrame(res.get("picks") or [])
    if picks.empty:
        raise ValueError("Ce backtest ne contient aucune sélection")
    picks["year"] = picks["date"].str[:4].astype(int)
    if start_year:
        picks = picks[picks["year"] >= start_year]
    if end_year:
        picks = picks[picks["year"] <= end_year]
    # les N premiers de chaque date, dans l'ordre de sélection du scanner
    picks = picks.sort_values(["date", "rang"]).groupby("date", group_keys=False).head(top_n)
    today = np.datetime64(date.today().isoformat())
    fx_today = _fx_usd_per_eur(ctx, today) if currency == "EUR" else 1.0
    names = ctx.store.companies_df(active_only=False).set_index("ticker")["name"].to_dict()

    rows = []
    for _, p in picks.iterrows():
        d0 = np.datetime64(p["date"])
        px = ctx.prices(p["ticker"], cache=True)
        n_date = (picks["date"] == p["date"]).sum()
        invest = amount / n_date
        if px is None:
            continue
        r, status = holding_return(px, d0, today)
        if r is None:
            continue
        fx_factor = 1.0
        if currency == "EUR":
            fx0 = _fx_usd_per_eur(ctx, d0)
            fx_factor = (fx0 / fx_today) if (fx0 and fx_today) else 1.0
        mult = (1 + r) * fx_factor
        rows.append({"annee": int(p["year"]), "date_achat": p["date"], "rang": int(p["rang"]), "ticker": p["ticker"],
                     "nom": names.get(p["ticker"]), "investi": invest, "valeur_aujourdhui": invest * mult,
                     "multiple": mult, "statut": status, "profils": p.get("profils")})
    lines = pd.DataFrame(rows)

    bench_def = benchmarks or res["params"].get("benchmarks") or ctx.cfg["backtest"]["benchmarks"]
    dates = sorted(picks["date"].unique())
    bench = {}
    for name, tk in bench_def.items():
        bpx = ctx.prices(tk, cache=True)
        if bpx is None:
            continue
        tot_inv, tot_val, per_year = 0.0, 0.0, {}
        for d in dates:
            r, _ = holding_return(bpx, np.datetime64(d), today)
            if r is None:
                continue
            fx_factor = 1.0
            if currency == "EUR":
                fx0 = _fx_usd_per_eur(ctx, np.datetime64(d))
                fx_factor = (fx0 / fx_today) if (fx0 and fx_today) else 1.0
            v = amount * (1 + r) * fx_factor
            tot_inv += amount
            tot_val += v
            per_year[int(str(d)[:4])] = v
        bench[name] = {"investi": tot_inv, "valeur": tot_val, "multiple": tot_val / tot_inv if tot_inv else None,
                       "par_annee": per_year}

    summary = {}
    if not lines.empty:
        inv, val = lines["investi"].sum(), lines["valeur_aujourdhui"].sum()
        m = lines["multiple"]
        summary = {
            "investi": inv, "valeur": val, "multiple": val / inv, "gain": val - inv,
            "lignes": len(lines), "en_hausse": int((m > 1).sum()), "en_baisse": int((m < 1).sum()),
            "x2_ou_plus": int((m >= 2).sum()), "x5_ou_plus": int((m >= 5).sum()), "x10_ou_plus": int((m >= 10).sum()),
            "perte_50_ou_plus": int((m <= 0.5).sum()), "perte_totale": int((m <= 0.01).sum()),
            "part_du_gain_top5": float(
                (lines.nlargest(5, "valeur_aujourdhui")["valeur_aujourdhui"].sum() - lines.nlargest(5, "valeur_aujourdhui")["investi"].sum())
                / (val - inv)) if val > inv else None,
            "taux_annuel": money_weighted_rate(lines, today),
        }
        for name, b in bench.items():
            b["taux_annuel"] = money_weighted_rate(
                pd.DataFrame([{"date_achat": f"{y}-{str(dates[0])[5:10]}", "investi": amount, "valeur_aujourdhui": v}
                              for y, v in b["par_annee"].items()]), today)
    per_year = (lines.groupby("annee").agg(investi=("investi", "sum"), valeur=("valeur_aujourdhui", "sum"),
                                            en_hausse=("multiple", lambda s: int((s > 1).sum())),
                                            en_baisse=("multiple", lambda s: int((s < 1).sum())),
                                            meilleure=("multiple", "max"), pire=("multiple", "min"))
                .reset_index()) if not lines.empty else pd.DataFrame()
    if not per_year.empty:
        per_year["multiple"] = per_year["valeur"] / per_year["investi"]
        for name, b in bench.items():
            per_year[f"{name} (même somme)"] = per_year["annee"].map(b["par_annee"])
    return {"params": {"backtest_id": backtest_id, "montant_annuel": amount, "top_n": top_n, "devise": currency,
                       "debut": int(lines["annee"].min()) if not lines.empty else None,
                       "fin": int(lines["annee"].max()) if not lines.empty else None, "date_valorisation": str(today)},
            "summary": summary, "benchmarks": bench, "per_year": per_year, "lines": lines}


def money_weighted_rate(lines: pd.DataFrame, today) -> float | None:
    """Taux de rendement annuel équivalent (TRI) de versements échelonnés."""
    if lines.empty:
        return None
    flows = lines.groupby("date_achat")["investi"].sum()
    final = lines["valeur_aujourdhui"].sum()
    t_end = pd.Timestamp(str(today))
    yrs = np.array([(t_end - pd.Timestamp(d)).days / 365.25 for d in flows.index])
    amts = flows.to_numpy()

    def f(r):
        return float(np.sum(amts * (1 + r) ** yrs) - final)

    lo, hi = -0.99, 2.0
    if f(lo) * f(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(lo) * f(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2
