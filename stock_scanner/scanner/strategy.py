"""Stratégie « satellites » : chaque année on investit un montant fixe dans des
entreprises TRÈS CONNUES (grande capitalisation à la date d'achat) choisies par
le scanner, on les garde, et on ne vend que si le scanner diagnostique un
déclin structurel.

Règles (toutes configurables, section `strategy` de config.yaml) :
  1. Univers « connu » : capitalisation >= min_market_cap à la date d'achat.
  2. Filtre de tendance : pas d'achat d'une action encore en chute.
  3. Diversification : au plus `max_per_sector` sociétés par secteur.
  4. Vente : si la baisse devient « structurelle », on vend et on réinvestit.
  5. Validation honnête : réglage sur 2012-2018 uniquement, vérification sur
     2019-aujourd'hui sans retoucher ; test sans le meilleur gagnant ; test
     avec un autre mois de départ.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ProcessPoolExecutor
from datetime import date

import numpy as np
import pandas as pd

from .analysis.features import market_cap_at
from .backtest import holding_return
from .config import load_config, resolve_path

log = logging.getLogger("scanner.strategy")

CACHE_DIR = "data/strategy_cache"


# ------------------------------------------------------------------ tendance
def trend_metrics(px, d) -> dict:
    """Indicateurs de tendance point-in-time (cours ajusté)."""
    i = px.idx(d)
    if i < 260:
        return {}
    a = px.adj[: i + 1]
    sma200 = float(np.mean(a[-200:]))
    out = {"sma200_ratio": float(a[-1] / sma200)}
    j12, j1 = i - 252, i - 21
    if j12 >= 0:
        out["mom_12_1"] = float(px.adj[j1] / px.adj[j12] - 1)
    j6 = i - 126
    out["ret_6m"] = float(a[-1] / px.adj[j6] - 1)
    return out


def passes_trend(row: dict, mode: str) -> bool:
    if mode == "none":
        return True
    if mode == "sma200":
        return (row.get("sma200_ratio") or 0) >= 1.0
    if mode == "mom":
        return (row.get("mom_12_1") if row.get("mom_12_1") is not None else -1) > 0
    if mode == "no_freefall":  # tolère une baisse, refuse la chute libre
        return (row.get("sma200_ratio") or 0) >= 0.9 or (row.get("ret_6m") or -1) > -0.15
    return True


# --------------------------------------------------------- pré-calcul (cache)
def _compute_date(args) -> tuple[str, list]:
    d_str, min_cap, cfg_path = args
    from .pipeline import analyze_company, make_context, score_universe

    cfg = load_config(cfg_path)
    ctx = make_context(cfg)
    d = np.datetime64(d_str)
    comp = ctx.store.companies_df(active_only=False)
    comp = comp[comp["source"] == "sec"]
    analyses = {}
    trend = {}
    for c in comp.to_dict("records"):
        t = c["ticker"]
        px = ctx.prices(t)
        if px is None or len(px) < 260 or px.first_date > d or px.dates[-1] < d - np.timedelta64(10, "D"):
            continue
        f = ctx.fundamentals(c)
        if f is None:
            continue
        mc = market_cap_at(f, px, d, float(ctx.adr_factors.get(t, 1.0)))
        if not mc or mc < min_cap:
            continue
        c = dict(c)
        c["summary"] = None  # thèmes sur le libellé d'industrie : pas d'information future
        try:
            a = analyze_company(ctx, c, d, f=f, px=px, with_history=True)
        except Exception:  # noqa: BLE001
            continue
        if a and a["features"].get("revenue"):
            analyses[t] = a
            trend[t] = trend_metrics(px, d)
    scored = score_universe(ctx, analyses, comp)
    rows = []
    for t, s in scored.items():
        ft = analyses[t]["features"]
        rows.append({"ticker": t, "score": s["score"]["global"], "turnaround": s["score"].get("turnaround"),
                     "profiles": ",".join(p["code"] for p in s["profiles"]), "opportunity": bool(s["opportunity"]),
                     "structural": bool(analyses[t]["diagnosis"].get("is_structural")),
                     "diagnosis": analyses[t]["diagnosis"].get("label"), "sector": ft.get("sector"),
                     "market_cap": ft.get("market_cap"), "risk": s["score"]["subscores"].get("risk"),
                     "country": ft.get("country"), "dd_ath": ft.get("dd_ath"),
                     **{f"s_{k}": v for k, v in s["score"]["subscores"].items()}, **trend.get(t, {})})
    return d_str, rows


def strategy_dates(months=(4, 10), start=2012, end=None) -> list[str]:
    end = end or date.today().year
    today = date.today().isoformat()
    return [f"{y}-{m:02d}-01" for y in range(start, end + 1) for m in months if f"{y}-{m:02d}-01" < today]


def precompute(dates: list[str], min_cap: float = 1e9, workers: int = 4, force: bool = False, progress=None,
               cache_dir: str = CACHE_DIR, cfg_path: str | None = None) -> dict:
    cdir = resolve_path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    out, todo = {}, []
    for d in dates:
        f = cdir / f"{d}.json"
        if f.exists() and not force:
            out[d] = json.loads(f.read_text())
        else:
            todo.append(d)
    if todo:
        cfg_path = cfg_path or load_config()["_path"]
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for i, (d, rows) in enumerate(ex.map(_compute_date, [(d, min_cap, cfg_path) for d in todo])):
                (cdir / f"{d}.json").write_text(json.dumps(rows))
                out[d] = rows
                if progress:
                    progress(i + 1, len(todo), f"Univers calculé au {d} : {len(rows)} sociétés")
    return out


# ------------------------------------------------------------- simulation
def select(rows: list[dict], rules: dict, exclude: set[str] | None = None) -> list[str]:
    exclude = exclude or set()
    cands = [r for r in rows if r["market_cap"] and r["market_cap"] >= rules["min_market_cap"]
             and r["ticker"] not in exclude and not r["structural"] and passes_trend(r, rules["trend"])]
    filt = rules.get("filter", "aucun")
    if rules.get("require_profile") or filt == "un_profil":
        cands = [r for r in cands if r["profiles"]]
    elif filt == "opportunites":
        cands = [r for r in cands if r.get("opportunity")]
    elif len(filt) == 1:
        cands = [r for r in cands if filt in (r.get("profiles") or "").split(",")]
    from .gridsearch import RANKS
    key = RANKS.get(rules.get("rank", "score"), RANKS["score"])
    cands = [r for r in cands if key(r) is not None]
    cands.sort(key=key, reverse=True)
    picks, per_sector = [], {}
    for r in cands:
        sec = r["sector"] or "n.d."
        if rules.get("max_per_sector") and per_sector.get(sec, 0) >= rules["max_per_sector"]:
            continue
        picks.append(r["ticker"])
        per_sector[sec] = per_sector.get(sec, 0) + 1
        if len(picks) >= rules["top_n"]:
            break
    return picks


class _Valuer:
    def __init__(self, ctx, currency: str):
        self.ctx, self.cur = ctx, currency

    def fx(self, d):
        return 1.0 if self.cur == "USD" else self.ctx.fx.rate(self.cur, str(d)[:10])

    def growth(self, ticker: str, d0, d1) -> float | None:
        px = self.ctx.prices(ticker, cache=True)
        if px is None:
            return None
        r, _ = holding_return(px, np.datetime64(str(d0)[:10]), np.datetime64(str(d1)[:10]))
        if r is None:
            return None
        f0, f1 = self.fx(d0), self.fx(d1)
        return (1 + r) * (f0 / f1 if (f0 and f1) else 1.0)


def simulate_strategy(ctx, cache: dict, dates: list[str], rules: dict, amount: float, value_date: str,
                      currency: str = "EUR", sell_rule: bool = True, exclude: set[str] | None = None) -> dict:
    val = _Valuer(ctx, currency)
    lots: list[dict] = []  # {ticker, date, invest}
    sales, buys = [], []
    for d in dates:
        rows = cache.get(d) or []
        by_t = {r["ticker"]: r for r in rows}
        cash = amount
        if sell_rule:
            keep = []
            for lot in lots:
                r = by_t.get(lot["ticker"])
                if r is not None and r["structural"]:
                    g = val.growth(lot["ticker"], lot["date"], d)
                    proceeds = lot["invest"] * (g if g is not None else 1.0)
                    cash += proceeds
                    sales.append({"date_vente": d, "ticker": lot["ticker"], "date_achat": lot["date"],
                                  "investi": lot["invest"], "produit": proceeds, "raison": r["diagnosis"]})
                else:
                    keep.append(lot)
            lots = keep
        picks = select(rows, rules, exclude)
        if not picks:
            continue  # pas de sélection : l'argent n'est pas investi (compté à 0 % de rendement)
        part = cash / len(picks)
        for t in picks:
            lots.append({"ticker": t, "date": d, "invest": part})
            buys.append({"date": d, "ticker": t, "montant": part})
    # valorisation finale
    lines = []
    for lot in lots:
        g = val.growth(lot["ticker"], lot["date"], value_date)
        lines.append({**lot, "valeur": lot["invest"] * (g if g is not None else 1.0), "multiple": g})
    total_in = amount * len(dates)
    final = sum(x["valeur"] for x in lines)
    # liquidités non investies (dates sans sélection)
    invested_dates = {b["date"] for b in buys}
    final += amount * sum(1 for d in dates if d not in invested_dates)
    flows = [(d, amount) for d in dates]
    out = {"investi": total_in, "valeur": final, "multiple": final / total_in if total_in else None,
           "tri": _irr(flows, final, value_date), "lignes": pd.DataFrame(lines), "ventes": pd.DataFrame(sales),
           "achats": pd.DataFrame(buys)}
    return out


def benchmark_dca(ctx, dates, amount, value_date, currency="EUR") -> dict:
    val = _Valuer(ctx, currency)
    out = {}
    for name, tk in ctx.cfg["backtest"]["benchmarks"].items():
        tot = 0.0
        for d in dates:
            px = ctx.prices(tk, cache=True)
            r, _ = holding_return(px, np.datetime64(d), np.datetime64(value_date))
            f0, f1 = val.fx(d), val.fx(value_date)
            tot += amount * (1 + r) * (f0 / f1 if (f0 and f1) else 1)
        out[name] = {"valeur": tot, "tri": _irr([(d, amount) for d in dates], tot, value_date)}
    return out


def _irr(flows, final, value_date) -> float | None:
    t_end = pd.Timestamp(value_date)
    yrs = np.array([(t_end - pd.Timestamp(d)).days / 365.25 for d, _ in flows])
    amts = np.array([a for _, a in flows])
    if final <= 0 or yrs.max() <= 0:
        return None

    def f(r):
        return float(np.sum(amts * (1 + r) ** yrs) - final)

    lo, hi = -0.99, 3.0
    if f(lo) * f(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if f(lo) * f(mid) <= 0 else (mid, hi)
    return (lo + hi) / 2


# ------------------------------------------------------- validation complète
VARIANTS = {
    "trend": ["none", "no_freefall", "sma200", "mom"],
    "max_per_sector": [0, 2],
}


def validate(ctx, amount: float = 5000, top_n: int = 10, min_cap: float = 1e10, currency: str = "EUR",
             split_year: int = 2019, progress=None) -> dict:
    """Choisit les règles sur la période d'apprentissage, les vérifie sur la suite."""
    april = strategy_dates((4,))
    october = strategy_dates((10,))
    cache = precompute(sorted(set(april + october)), progress=progress)
    today = date.today().isoformat()
    learn = [d for d in april if int(d[:4]) < split_year]
    test = [d for d in april if int(d[:4]) >= split_year]
    learn_end = f"{split_year}-04-01"
    results = []
    for trend in VARIANTS["trend"]:
        for mps in VARIANTS["max_per_sector"]:
            rules = {"min_market_cap": min_cap, "trend": trend, "max_per_sector": mps, "top_n": top_n}
            r_learn = simulate_strategy(ctx, cache, learn, rules, amount, learn_end, currency)
            r_test = simulate_strategy(ctx, cache, test, rules, amount, today, currency)
            results.append({"tendance": trend, "max_par_secteur": mps or "illimité",
                            "tri_apprentissage": r_learn["tri"], "tri_verification": r_test["tri"], "_rules": rules})
    best = max(results, key=lambda x: x["tri_apprentissage"] or -1)
    rules = best["_rules"]
    full_apr = simulate_strategy(ctx, cache, april, rules, amount, today, currency)
    full_oct = simulate_strategy(ctx, cache, october, rules, amount, today, currency)
    no_sell = simulate_strategy(ctx, cache, april, rules, amount, today, currency, sell_rule=False)
    # sans le meilleur gagnant : on l'interdit, la société suivante prend sa place
    lines = full_apr["lignes"]
    top = lines.assign(gain=lines["valeur"] - lines["invest"]).groupby("ticker")["gain"].sum().sort_values(ascending=False)
    best_t = top.index[0] if len(top) else None
    no_best = simulate_strategy(ctx, cache, april, rules, amount, today, currency, exclude={best_t} if best_t else None)
    return {
        "regles_choisies": {k: v for k, v in best.items() if k != "_rules"} | {"min_market_cap": min_cap, "top_n": top_n},
        "variantes": [{k: v for k, v in r.items() if k != "_rules"} for r in results],
        "apprentissage": {"dates": learn, "valorise_au": learn_end,
                          "indices": benchmark_dca(ctx, learn, amount, learn_end, currency)},
        "verification": {"dates": test, "resultat": simulate_strategy(ctx, cache, test, rules, amount, today, currency),
                         "indices": benchmark_dca(ctx, test, amount, today, currency)},
        "complet_avril": full_apr, "indices_avril": benchmark_dca(ctx, april, amount, today, currency),
        "complet_octobre": full_oct, "indices_octobre": benchmark_dca(ctx, october, amount, today, currency),
        "sans_regle_de_vente": no_sell, "meilleur_gagnant": best_t, "sans_meilleur_gagnant": no_best,
    }


# --------------------------------------------------------- sélection du jour
def todays_selection(ctx, rules: dict, exclude_indices: bool = True, run_id: int | None = None) -> pd.DataFrame:
    """Applique les règles de la stratégie au dernier run du scanner (aujourd'hui)."""
    df = ctx.store.scores_df(run_id)
    if df.empty:
        return df
    from .analysis.qualitative import detect_themes
    from .scoring import score_company
    same_as_test = ctx.cfg.get("strategy", {}).get("theme_source", "industry") == "industry"
    rows = []
    for r in df.to_dict("records"):
        det = ctx.store.score_details(r["ticker"], run_id) or {}
        if same_as_test and det.get("features"):
            # Même méthode que les tests historiques : thèmes détectés sur le seul libellé d'industrie
            ft = dict(det["features"])
            ft["theme_tailwind"] = detect_themes(None, ft.get("industry"), ft.get("sector"), ctx.cfg.get("themes"))["tailwind"]
            sc = score_company(ft, ctx.cfg)
            det = dict(det, score=sc)
            r = dict(r, global_score=sc["global"])
        px = ctx.prices(r["ticker"])
        tr = trend_metrics(px, np.datetime64(date.today().isoformat())) if px is not None else {}
        rows.append({"ticker": r["ticker"], "name": r["name"], "sector": r["sector"], "score": r["global_score"],
                     "personal_score": r["personal_score"], "profiles": r["profiles"] or "",
                     "structural": bool((det.get("diagnosis") or {}).get("is_structural")),
                     "market_cap": r["market_cap"], "in_ndx": r["in_ndx"], "in_sp500": r["in_sp500"],
                     "risk_level": r["risk_level"], "drawdown": r["drawdown"], "opportunity": bool(r["is_opportunity"]),
                     "turnaround": r.get("turnaround"), "risk": r.get("risk"),
                     **{f"s_{k}": v for k, v in ((det.get("score") or {}).get("subscores") or {}).items()}, **tr})
    excl = {x["ticker"] for x in rows if x["in_ndx"] == 1} if exclude_indices else set()
    # la note de conviction (score personnalisé) sert de critère de tri si elle existe
    # la note de conviction (watchlist) ajuste le critère de classement : ±N points par niveau
    pts = ctx.cfg["scoring"].get("conviction_points_per_level", 4)
    conv = {r["ticker"]: r["conviction"] for r in ctx.store.query("SELECT ticker, conviction FROM watchlist")}
    key = {"score": "score", "potentiel": "s_potential", "valorisation": "s_valuation", "qualite": "s_quality",
           "croissance": "s_growth", "avantage_conc": "s_moat", "retournement": "turnaround"}.get(rules.get("rank", "score"))
    for x in rows:
        c = conv.get(x["ticker"])
        if c and key and x.get(key) is not None:
            x[key] = x[key] + (int(c) - 3) * pts
    # Analyse guidée : on écarte les « Ne verse pas » et on prend la suivante
    from .guide import analyze as guide
    wide = dict(rules, top_n=max(rules["top_n"] * 4, 30))
    cands = select(rows, wide, excl)
    by = {x["ticker"]: x for x in rows}
    comp = ctx.store.companies_df(active_only=False).set_index("ticker")
    good, watch, rejected = [], [], []
    for t in cands:
        det = ctx.store.score_details(t, run_id) or {}
        c = comp.loc[t].to_dict() | {"ticker": t} if t in comp.index else {"ticker": t}
        g = guide(det, c)
        row = dict(by[t], verdict=g["verdict"], verdict_label=g["verdict_label"], raison=g["raison"])
        (good if g["verdict"] == "✅" else watch if g["verdict"] == "⚠️" else rejected).append(row)
        if len(good) >= rules["top_n"]:
            break
    # d'abord les « Verse », complétées si besoin par des « À surveiller »
    final = good[: rules["top_n"]] + watch[: max(0, rules["top_n"] - len(good))]
    out = pd.DataFrame(final)
    out.attrs["rejected"] = rejected
    out.attrs["watch"] = [w for w in watch if w not in final]
    return out
