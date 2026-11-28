"""Test massif de configurations de la stratégie « achat annuel et conservation ».

Pour éviter de se tromper avec le meilleur résultat dû au hasard (sur-ajustement),
chaque configuration est évaluée sur :
  * la période d'apprentissage (achats 2012-2018, valorisés en avril 2019),
  * la période de vérification (achats 2019-2026, valorisés aujourd'hui),
  * la période complète avec achat en avril ET en octobre,
puis comparée au Nasdaq-100 sur exactement les mêmes versements.
Un score de robustesse = le PLUS FAIBLE des écarts vs Nasdaq sur ces tests.
"""
from __future__ import annotations

import itertools
import json
import logging
import math
from concurrent.futures import ProcessPoolExecutor
from datetime import date

import numpy as np
import pandas as pd

from .backtest import holding_return
from .config import load_config, resolve_path
from .strategy import _irr, passes_trend, precompute, strategy_dates

log = logging.getLogger("scanner.grid")

RANKS = {
    "score": lambda r: r.get("score"),
    "potentiel": lambda r: r.get("s_potential"),
    "valorisation": lambda r: r.get("s_valuation"),
    "qualite": lambda r: r.get("s_quality"),
    "croissance": lambda r: r.get("s_growth"),
    "avantage_conc": lambda r: r.get("s_moat"),
    "retournement": lambda r: r.get("turnaround"),
    "qualite+valo": lambda r: _avg(r.get("s_quality"), r.get("s_valuation")),
    "score-risque": lambda r: None if r.get("score") is None else r["score"] - 0.5 * (r.get("risk") or 0),
}
FILTERS = ["aucun", "opportunites", "un_profil", "A", "B", "C", "D", "E", "F"]
CHINA = {"China", "Hong Kong", "Macau"}


def _avg(a, b):
    return None if a is None or b is None else (a + b) / 2


# ------------------------------------------------------------ état worker
_W: dict = {}


def _init(cache_dates, cache_dir="data/strategy_cache"):
    from .pipeline import make_context
    cfg = load_config()
    _W["ctx"] = make_context(cfg)
    _W["cache"] = precompute(cache_dates, cache_dir=cache_dir)
    _W["growth"] = {}
    _W["sorted"] = {}
    _W["today"] = date.today().isoformat()


def _growth(t, d0, d1):
    k = (t, d0, d1)
    g = _W["growth"].get(k)
    if g is None and k not in _W["growth"]:
        ctx = _W["ctx"]
        px = ctx.prices(t, cache=True)
        g = None
        if px is not None:
            r, _ = holding_return(px, np.datetime64(d0), np.datetime64(d1))
            if r is not None:
                f0, f1 = ctx.fx.rate("EUR", d0), ctx.fx.rate("EUR", d1)
                g = (1 + r) * (f0 / f1 if f0 and f1 else 1.0)
        _W["growth"][k] = g
    return g


def _ranked(d, rank):
    k = (d, rank)
    if k not in _W["sorted"]:
        fn = RANKS[rank]
        rows = [r for r in _W["cache"].get(d, []) if fn(r) is not None]
        _W["sorted"][k] = sorted(rows, key=fn, reverse=True)
    return _W["sorted"][k]


def _select(d, c, exclude=frozenset()):
    picks, per_sec = [], {}
    for r in _ranked(d, c["rank"]):
        if (r.get("market_cap") or 0) < c["min_cap"] or r["ticker"] in exclude or r.get("structural"):
            continue
        f = c["filter"]
        if f == "opportunites" and not r.get("opportunity"):
            continue
        if f == "un_profil" and not r.get("profiles"):
            continue
        if f in "ABCDEF" and len(f) == 1 and f not in (r.get("profiles") or "").split(","):
            continue
        if not passes_trend(r, c["trend"]):
            continue
        if c["excl"] in ("financieres", "fin+chine") and r.get("sector") == "Financial Services":
            continue
        if c["excl"] in ("chine", "fin+chine") and r.get("country") in CHINA:
            continue
        sec = r.get("sector") or "n.d."
        if c["max_sec"] and per_sec.get(sec, 0) >= c["max_sec"]:
            continue
        picks.append(r["ticker"])
        per_sec[sec] = per_sec.get(sec, 0) + 1
        if len(picks) >= c["top"]:
            break
    return picks


def simulate(c: dict, dates: list[str], value_date: str, amount: float = 1000.0, exclude=frozenset()) -> dict:
    lots = []  # [ticker, date, invest]
    uninvested = 0.0
    n_lines = 0
    for d in dates:
        cash = amount
        if c["hold"] != "toujours":
            by_t = {r["ticker"]: r for r in _W["cache"].get(d, [])} if c["hold"] == "vente_declin" else None
            keep = []
            for lot in lots:
                sell = False
                if c["hold"] == "5ans" and int(d[:4]) - int(lot[1][:4]) >= 5:
                    sell = True
                elif c["hold"] == "vente_declin":
                    r = by_t.get(lot[0])
                    sell = bool(r and r.get("structural"))
                if sell:
                    g = _growth(lot[0], lot[1], d)
                    cash += lot[2] * (g if g is not None else 1.0)
                else:
                    keep.append(lot)
            lots = keep
        picks = _select(d, c, exclude)
        if not picks:
            uninvested += cash
            continue
        for t in picks:
            lots.append([t, d, cash / len(picks)])
        n_lines += len(picks)
    final = uninvested
    gains = {}
    for t, d0, inv in lots:
        g = _growth(t, d0, value_date)
        v = inv * (g if g is not None else 1.0)
        final += v
        gains[t] = gains.get(t, 0.0) + v - inv
    tri = _irr([(d, amount) for d in dates], final, value_date)
    top = max(gains, key=gains.get) if gains else None
    return {"tri": tri, "multiple": final / (amount * len(dates)), "lignes": n_lines, "top": top,
            "part_top": (gains[top] / max(1e-9, final - amount * len(dates))) if top and final > amount * len(dates) else None}


def _eval_config(c):
    today = _W["today"]
    apr, octo = strategy_dates((4,)), strategy_dates((10,))
    learn = [d for d in apr if d < "2019-01-01"]
    verify = [d for d in apr if d >= "2019-01-01"]
    out = dict(c)
    for key, ds, vd in (("apprentissage", learn, "2019-04-01"), ("verification", verify, today),
                        ("complet_avril", apr, today), ("complet_octobre", octo, today)):
        r = simulate(c, ds, vd)
        out[f"tri_{key}"] = r["tri"]
        if key == "complet_avril":
            out["meilleure_ligne"] = r["top"]
            out["part_meilleure_ligne"] = r["part_top"]
            out["nb_lignes"] = r["lignes"]
    return out


def _eval_no_top(args):
    c, banned = args
    apr = strategy_dates((4,))
    r = simulate(c, apr, _W["today"], exclude=frozenset(banned))
    return r["tri"]


def benchmarks() -> dict:
    """TRI du Nasdaq-100 / S&P 500 / MSCI World pour chaque jeu de versements."""
    from .pipeline import make_context
    ctx = make_context()
    today = date.today().isoformat()
    apr, octo = strategy_dates((4,)), strategy_dates((10,))
    sets = {"apprentissage": ([d for d in apr if d < "2019-01-01"], "2019-04-01"),
            "verification": ([d for d in apr if d >= "2019-01-01"], today),
            "complet_avril": (apr, today), "complet_octobre": (octo, today)}
    out = {}
    for name, tk in ctx.cfg["backtest"]["benchmarks"].items():
        px = ctx.prices(tk)
        for key, (ds, vd) in sets.items():
            tot = 0.0
            for d in ds:
                r, _ = holding_return(px, np.datetime64(d), np.datetime64(vd))
                f0, f1 = ctx.fx.rate("EUR", d), ctx.fx.rate("EUR", vd)
                tot += 1000 * (1 + r) * (f0 / f1)
            out[(name, key)] = _irr([(d, 1000) for d in ds], tot, vd)
    return out


def build_grid() -> list[dict]:
    base = dict(max_sec=0, excl="aucun", hold="toujours")
    grid = []
    # A : grille principale
    for cap, top, rank, filt, trend in itertools.product([1e9, 2e9, 5e9, 1e10, 2e10, 5e10], [5, 10, 15, 20, 30],
                                                         list(RANKS), ["aucun", "opportunites", "un_profil"],
                                                         ["none", "no_freefall", "sma200", "mom"]):
        grid.append(dict(base, min_cap=cap, top=top, rank=rank, filter=filt, trend=trend))
    # B : profils seuls
    for cap, top, filt, rank in itertools.product([1e9, 2e9, 5e9, 1e10, 2e10], [5, 10, 20], list("ABCDEF"),
                                                  ["score", "retournement"]):
        grid.append(dict(base, min_cap=cap, top=top, rank=rank, filter=filt, trend="none"))
    return grid


def variants_of(c: dict) -> list[dict]:
    out = []
    for max_sec, excl, hold in itertools.product([0, 2, 3], ["aucun", "financieres", "chine", "fin+chine"],
                                                 ["toujours", "5ans", "vente_declin"]):
        if (max_sec, excl, hold) == (c["max_sec"], c["excl"], c["hold"]):
            continue
        out.append(dict(c, max_sec=max_sec, excl=excl, hold=hold))
    return out


def run(workers: int = 4, progress=None) -> pd.DataFrame:
    cache_dates = sorted(set(strategy_dates((4,)) + strategy_dates((10,))))
    precompute(cache_dates)  # doit déjà exister
    bench = benchmarks()
    grid = build_grid()
    rows = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(cache_dates,)) as ex:
        for i, r in enumerate(ex.map(_eval_config, grid, chunksize=40)):
            rows.append(r)
            if progress and (i + 1) % 200 == 0:
                progress(i + 1, len(grid), "grille principale")
        df = _score(pd.DataFrame(rows), bench)
        # C : variantes (secteurs, exclusions, durée de détention) des 40 configurations les plus robustes
        best = df.sort_values("robustesse", ascending=False).head(40).to_dict("records")
        extra = [v for c in best for v in variants_of({k: c[k] for k in ("min_cap", "top", "rank", "filter", "trend",
                                                                          "max_sec", "excl", "hold")})]
        rows2 = []
        for i, r in enumerate(ex.map(_eval_config, extra, chunksize=40)):
            rows2.append(r)
            if progress and (i + 1) % 200 == 0:
                progress(i + 1, len(extra), "variantes")
        df = _score(pd.concat([df[[c for c in df.columns if c in rows[0]]], pd.DataFrame(rows2)], ignore_index=True), bench)
        df = df.drop_duplicates(subset=["min_cap", "top", "rank", "filter", "trend", "max_sec", "excl", "hold"])
        # D : sans la meilleure ligne, pour les 30 plus robustes
        top30 = df.sort_values("robustesse", ascending=False).head(30)
        args = [({k: r[k] for k in ("min_cap", "top", "rank", "filter", "trend", "max_sec", "excl", "hold")},
                 [r["meilleure_ligne"]] if r["meilleure_ligne"] else []) for r in top30.to_dict("records")]
        no_top = list(ex.map(_eval_no_top, args))
    df["tri_sans_meilleure_ligne"] = np.nan
    df.loc[top30.index, "tri_sans_meilleure_ligne"] = no_top
    df["ecart_sans_meilleure_vs_ndx"] = df["tri_sans_meilleure_ligne"] - bench[("Nasdaq-100", "complet_avril")]
    df.to_csv(resolve_path("data/grid_results.csv"), index=False)
    with open(resolve_path("data/grid_benchmarks.json"), "w") as f:
        json.dump({f"{k[0]}|{k[1]}": v for k, v in bench.items()}, f)
    return df


def _score(df: pd.DataFrame, bench: dict) -> pd.DataFrame:
    for key in ("apprentissage", "verification", "complet_avril", "complet_octobre"):
        df[f"ecart_{key}"] = df[f"tri_{key}"] - bench[("Nasdaq-100", key)]
    df["robustesse"] = df[["ecart_apprentissage", "ecart_verification", "ecart_complet_octobre"]].min(axis=1)
    return df
