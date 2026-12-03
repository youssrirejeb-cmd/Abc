"""Protocole de validation de la stratégie satellites (tests 3 à 15).

Stratégie testée (règle retenue) : chaque année à la date d'achat, 10 sociétés
>= 10 Md$, ayant au moins un profil, sans déclin structurel, HORS membres du
Nasdaq-100 À CETTE DATE, classées par score « potentiel » ; achat à parts
égales, aucune vente, valorisation à aujourd'hui, en euros, coûts déduits.

Limites connues (non corrigeables ici) :
  * sociétés disparues de la Bourse absentes (test 1 impossible faute de données) ;
  * l'analyse guidée (verdicts) n'est pas rejouée dans le passé : elle s'appuie
    sur des scénarios non conservés dans l'historique ;
  * les données XBRL débutent vers 2009 : ni 2000, ni 2008.
"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd

from .backtest import holding_return
from .config import resolve_path
from .strategy import _irr, precompute, strategy_dates

RENAMES = {"FB": "META", "PCLN": "BKNG", "CTRP": "TCOM", "SYMC": "GEN", "NLOK": "GEN", "KFT": "MDLZ",
           "MYL": "VTRS", "GOOG": "GOOGL", "DISCA": "WBD", "VIAB": "PARA", "BRK.B": "BRK-B"}

COST_BUY = 0.0015 + 0.0010   # change 0,15 % (Trading 212) + écart achat-vente ~0,10 %
COST_SELL = 0.0015 + 0.0010  # à la valorisation finale (comme si on vendait)
DIV_WITHHOLDING = 0.15       # retenue à la source sur dividendes US (avec W-8BEN)
ETF_COST = 0.0005            # ETF coté en £ : pas de change


class Lab:
    def __init__(self, ctx, ndx_path="data/ndx_history.json", cache_dir="data/strategy_cache", excl_ndx=True):
        self.ctx = ctx
        self.cache_dir = cache_dir
        self.excl_default = excl_ndx
        self.today = date.today().isoformat()
        try:
            raw = json.load(open(resolve_path(ndx_path)))
        except FileNotFoundError:
            raw = {}
        self.ndx = {}
        for d, v in raw.items():
            tk = {RENAMES.get(t, t) for t in v.get("tickers", [])}
            if len(tk) >= 80:  # liste exploitable
                self.ndx[d] = tk
        self._g = {}
        self.cache = {}

    def load(self, dates):
        self.cache.update(precompute(sorted(set(dates)), cache_dir=self.cache_dir))

    # -------------------------------------------------------------- prix
    def growth(self, t, d0, d1=None, etf=False):
        d1 = d1 or self.today
        k = (t, d0, d1, etf)
        if k in self._g:
            return self._g[k]
        px = self.ctx.prices(t, cache=True)
        g = None
        if px is not None:
            r_tot, _ = holding_return(px, np.datetime64(d0), np.datetime64(d1))
            if r_tot is not None:
                i0, i1 = px.idx(np.datetime64(d0)), px.idx(np.datetime64(d1))
                if i0 >= 0 and i1 >= 0 and r_tot > -1:
                    g_px = px.close[i1] / px.close[i0]
                    g_tot = 1 + r_tot
                    div = max(g_tot / g_px, 1.0) if g_px > 0 else 1.0
                    g = g_px * div ** (1 - DIV_WITHHOLDING)  # dividendes nets de la retenue US
                else:
                    g = 1 + r_tot
                f0, f1 = self.ctx.fx.rate("EUR", d0), self.ctx.fx.rate("EUR", d1)
                g *= (f0 / f1) if (f0 and f1) else 1.0
                c = ETF_COST if etf else COST_BUY
                g *= (1 - c) * (1 - (ETF_COST if etf else COST_SELL))
        self._g[k] = g
        return g

    # -------------------------------------------------------------- univers
    def ndx_proxy(self, d):
        """Reconstitution selon la règle de l'indice : les 100 plus grosses sociétés non financières
        cotées au Nasdaq (capitalisations de l'époque)."""
        if not hasattr(self, "_exch"):
            comp = self.ctx.store.companies_df(active_only=False)
            self._exch = dict(zip(comp["ticker"], comp["exchange"]))
        rows = [r for r in self.cache.get(d, []) if self._exch.get(r["ticker"]) == "Nasdaq"
                and r.get("sector") != "Financial Services" and r.get("market_cap")]
        rows.sort(key=lambda r: -r["market_cap"])
        return {r["ticker"] for r in rows[:100]}

    def ndx_at(self, d):
        if d in self.ndx:
            return self.ndx[d]
        # liste réelle la plus proche AVANT d, si elle date de moins de 8 mois ; sinon reconstitution
        prev = [x for x in self.ndx if x <= d and (pd.Timestamp(d) - pd.Timestamp(x)).days < 240]
        if prev:
            return self.ndx[max(prev)]
        return self.ndx_proxy(d)

    def proxy_accuracy(self) -> dict:
        out = {}
        for d, real in sorted(self.ndx.items()):
            if d in self.cache:
                prox = self.ndx_proxy(d)
                inter = len(prox & real)
                out[d] = {"reels": len(real), "reconstitues": len(prox), "communs": inter}
        return out

    def pool(self, d, min_cap=1e10, excl_ndx=None, need_profile=True):
        excl_ndx = self.excl_default if excl_ndx is None else excl_ndx
        excl = self.ndx_at(d) if excl_ndx else set()
        if excl is None:
            excl = set()
        out = []
        for r in self.cache.get(d, []):
            if (r.get("market_cap") or 0) < min_cap or r.get("structural"):
                continue
            if r["ticker"] in excl:
                continue
            if need_profile and not r.get("profiles"):
                continue
            if r.get("s_potential") is None:
                continue
            out.append(r)
        return out

    def pick(self, d, top=10, min_cap=1e10, excl_ndx=None, worst=False, banned=frozenset()):
        p = [r for r in self.pool(d, min_cap, excl_ndx) if r["ticker"] not in banned]
        p.sort(key=lambda r: r["s_potential"], reverse=not worst)
        return [r["ticker"] for r in p[:top]]

    # -------------------------------------------------------------- simulation
    def run(self, picks_by_date: dict, amount=5000.0, value_date=None):
        vd = value_date or self.today
        lines = []
        uninv = 0.0
        for d, picks in picks_by_date.items():
            if not picks:
                uninv += amount
                continue
            for t in picks:
                g = self.growth(t, d, vd)
                inv = amount / len(picks)
                lines.append({"date": d, "ticker": t, "investi": inv, "multiple": g, "valeur": inv * (g if g is not None else 1.0)})
        df = pd.DataFrame(lines)
        final = df["valeur"].sum() + uninv if len(df) else uninv
        tri = _irr([(d, amount) for d in picks_by_date], final, vd)
        return {"valeur": final, "investi": amount * len(picks_by_date), "tri": tri,
                "mediane_ligne": float(df["multiple"].median()) if len(df) else None, "lignes": df}

    def bench(self, dates, tk="QQQ", amount=5000.0, value_date=None):
        vd = value_date or self.today
        tot = sum(amount * (self.growth(tk, d, vd, etf=True) or 1.0) for d in dates)
        return {"valeur": tot, "tri": _irr([(d, amount) for d in dates], tot, vd)}

    def strategy_picks(self, dates, **kw):
        return {d: self.pick(d, **kw) for d in dates}


def run_protocol(ctx, n_random=10000, seed=0, progress=print, cache_dir="data/strategy_cache",
                 excl_ndx=True) -> dict:
    lab = Lab(ctx, cache_dir=cache_dir, excl_ndx=excl_ndx)
    apr = strategy_dates((4,))
    octo, mar, may = strategy_dates((10,)), strategy_dates((3,)), strategy_dates((5,))
    lab.load(apr + octo + [d for d in mar + may if (resolve_path(cache_dir) / f"{d}.json").exists()])
    R: dict = {"ndx_dates_disponibles": sorted(lab.ndx), "precision_reconstitution": lab.proxy_accuracy()}
    res = lambda r: {k: r[k] for k in ("valeur", "investi", "tri", "mediane_ligne")}  # noqa: E731
    base_picks = lab.strategy_picks(apr)
    base = lab.run(base_picks)
    R["strategie"] = res(base)
    R["benchmarks"] = {n: lab.bench(apr, tk) for n, tk in (("Nasdaq-100", "QQQ"), ("S&P 500", "SPY"),
                                                            ("MSCI World", "^990100-USD-STRD"))}
    R["achats"] = {d: p for d, p in base_picks.items()}
    # T3 : sans exclusion du Nasdaq-100 (ancien test)
    R["T3_variante_exclusion_inverse"] = res(lab.run(lab.strategy_picks(apr, excl_ndx=not excl_ndx)))
    progress("T3 ok")
    # T5 : tirages aléatoires dans le même univers de candidats
    rng = np.random.default_rng(seed)
    pools = {d: [r["ticker"] for r in lab.pool(d)] for d in apr}
    tris, meds = [], []
    for i in range(n_random):
        picks = {d: list(rng.choice(p, size=min(10, len(p)), replace=False)) if p else [] for d, p in pools.items()}
        r = lab.run(picks)
        tris.append(r["tri"])
        meds.append(r["mediane_ligne"])
        if (i + 1) % 2000 == 0:
            progress(f"T5 {i + 1}/{n_random}")
    tris = np.array([t for t in tris if t is not None])
    R["T5_aleatoire"] = {"centile_strategie": float((tris < base["tri"]).mean() * 100),
                         "moyenne": float(tris.mean()), "p50": float(np.percentile(tris, 50)),
                         "p95": float(np.percentile(tris, 95)), "p99": float(np.percentile(tris, 99)),
                         "p99_9": float(np.percentile(tris, 99.9)), "taille_univers_moy": float(np.mean([len(p) for p in pools.values()]))}
    # T6 : correction multi-essais (approx. Bonferroni sur ~50 configurations indépendantes parmi 4 820)
    R["T6_seuil_corrige"] = {"essais_effectifs_supposes": 50, "centile_requis": 100 * (1 - 0.05 / 50)}
    # T7 : plateau (±20 % sur la taille minimale et le nombre de sociétés)
    R["T7_plateau"] = {}
    for lab_, kw in (("cap 8 Md$", {"min_cap": 8e9}), ("cap 12 Md$", {"min_cap": 1.2e10}),
                     ("top 8", {"top": 8}), ("top 12", {"top": 12})):
        R["T7_plateau"][lab_] = res(lab.run(lab.strategy_picks(apr, **kw)))
    progress("T7 ok")
    # T8 : retrait des gagnants (remplacés par la société suivante)
    gains = base["lignes"].assign(g=lambda x: x["valeur"] - x["investi"]).groupby("ticker")["g"].sum().sort_values(ascending=False)
    top3 = list(gains.index[:3])
    R["T8_meilleurs"] = top3
    R["T8_sans_top1"] = res(lab.run(lab.strategy_picks(apr, banned=frozenset(top3[:1]))))
    R["T8_sans_top3"] = res(lab.run(lab.strategy_picks(apr, banned=frozenset(top3))))
    # T10 : contrôle négatif (les 10 pires scores de potentiel)
    R["T10_pires"] = res(lab.run(lab.strategy_picks(apr, worst=True)))
    progress("T8/T10 ok")
    # T13 : autres mois
    R["T13_mois"] = {}
    for name, ds in (("mars", mar), ("mai", may), ("octobre", octo)):
        ds = [d for d in ds if d in lab.cache]
        if len(ds) >= 10:
            R["T13_mois"][name] = {"strategie": res(lab.run(lab.strategy_picks(ds))), "nasdaq": lab.bench(ds)}
    # T15 : découpage de la période (cohortes achetées dans chaque fenêtre, valorisées aujourd'hui)
    R["T15_periodes"] = {}
    for name, (a, b) in (("2012-2018 (réglage)", (2012, 2018)), ("2019-2022 (validation)", (2019, 2022)),
                         ("2023-2026 (test)", (2023, 2026))):
        ds = [d for d in apr if a <= int(d[:4]) <= b]
        R["T15_periodes"][name] = {"strategie": res(lab.run({d: base_picks[d] for d in ds})), "nasdaq": lab.bench(ds),
                                   "aleatoire_moyen": None}
        # aléatoire sur la même fenêtre
        t_ = []
        for _ in range(2000):
            r = lab.run({d: list(rng.choice(pools[d], size=min(10, len(pools[d])), replace=False)) if pools[d] else []
                         for d in ds})
            t_.append(r["tri"])
        t_ = np.array([x for x in t_ if x is not None])
        R["T15_periodes"][name]["aleatoire_moyen"] = float(t_.mean())
        R["T15_periodes"][name]["centile_vs_aleatoire"] = float((t_ < R["T15_periodes"][name]["strategie"]["tri"]).mean() * 100)
    progress("T13/T15 ok")
    # T14 : rappel des grands gagnants (angle mort)
    R["T14_rappel"] = recall(lab, apr, base_picks)
    # T9 : alpha ajusté des facteurs (ETF de facteurs)
    try:
        R["T9_facteurs"] = factor_alpha(lab, base_picks)
    except Exception as exc:  # noqa: BLE001
        R["T9_facteurs"] = {"erreur": str(exc)}
    progress("T9/T14 ok")
    return R


def recall(lab: Lab, apr, base_picks) -> dict:
    """Les 50 meilleures performances (avril 2012 → aujourd'hui) parmi les sociétés de la base :
    étaient-elles dans l'univers (>= 10 Md$, hors Nasdaq-100) et le scanner les a-t-il prises ?"""
    d0 = apr[0]
    perf = []
    for r in lab.cache.get(d0, []):
        g = lab.growth(r["ticker"], d0)
        if g:
            perf.append((r["ticker"], g, r.get("market_cap") or 0))
    perf.sort(key=lambda x: -x[1])
    top = perf[:50]
    bought = {t for ps in base_picks.values() for t in ps}
    rows = []
    for t, g, mc in top:
        in_univ = any(t in [x["ticker"] for x in lab.pool(d)] for d in apr[:5])
        in_ndx = any(t in (lab.ndx_at(d) or set()) for d in apr[:5])
        rows.append({"ticker": t, "multiple": round(g, 1), "capi_2012_Md": round(mc / 1e9, 1), "dans_univers": in_univ,
                     "au_nasdaq100": in_ndx, "achete": t in bought})
    df = pd.DataFrame(rows)
    return {"liste": rows, "achetes": int(df["achete"].sum()), "dans_univers": int(df["dans_univers"].sum()),
            "trop_petits_en_2012": int((df["capi_2012_Md"] < 10).sum()), "au_nasdaq100": int(df["au_nasdaq100"].sum())}


def factor_alpha(lab: Lab, base_picks) -> dict:
    """Régression des rendements mensuels des cohortes (portefeuille de l'année, 12 mois) sur
    des ETF de facteurs : marché (SPY), taille (IWM-SPY), value (IWD-IWF), momentum (MTUM-SPY),
    qualité (QUAL-SPY). Proxy de Fama-French 5 + momentum (le site de K. French n'est pas accessible)."""
    import yfinance as yf

    etfs = ["SPY", "IWM", "IWD", "IWF", "MTUM", "QUAL"]
    raw = yf.download(etfs, start="2013-08-01", auto_adjust=True, progress=False)["Close"].resample("ME").last()
    fr = raw.pct_change().dropna()
    fac = pd.DataFrame({"MKT": fr["SPY"], "SMB": fr["IWM"] - fr["SPY"], "HML": fr["IWD"] - fr["IWF"],
                        "MOM": fr["MTUM"] - fr["SPY"], "QMJ": fr["QUAL"] - fr["SPY"]})
    # rendements mensuels USD de la cohorte en cours (achat d'avril, détention 12 mois, équipondéré)
    rets = {}
    dates = sorted(base_picks)
    for i, d in enumerate(dates):
        end = dates[i + 1] if i + 1 < len(dates) else lab.today
        cols = []
        for t in base_picks[d]:
            px = lab.ctx.prices(t, cache=True)
            if px is None:
                continue
            s = px.series()["adj_close"]
            s = s[(s.index >= pd.Timestamp(d)) & (s.index <= pd.Timestamp(end))].resample("ME").last().pct_change()
            cols.append(s)
        if cols:
            m = pd.concat(cols, axis=1).mean(axis=1)
            for k, v in m.dropna().items():
                rets[k] = v
    y = pd.Series(rets).sort_index()
    df = pd.concat([y.rename("P"), fac], axis=1).dropna()
    X = np.column_stack([np.ones(len(df)), df[["MKT", "SMB", "HML", "MOM", "QMJ"]].to_numpy()])
    yy = df["P"].to_numpy()
    beta, *_ = np.linalg.lstsq(X, yy, rcond=None)
    resid = yy - X @ beta
    s2 = resid @ resid / (len(yy) - X.shape[1])
    cov = s2 * np.linalg.inv(X.T @ X)
    se = np.sqrt(np.diag(cov))
    names = ["alpha", "MKT", "SMB", "HML", "MOM", "QMJ"]
    return {"mois": len(df), "alpha_annuel": float((1 + beta[0]) ** 12 - 1),
            "t_alpha": float(beta[0] / se[0]),
            "coefs": {n: {"coef": float(b), "t": float(b / s)} for n, b, s in zip(names, beta, se)},
            "r2": float(1 - resid.var() / yy.var())}
