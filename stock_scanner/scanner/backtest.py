"""Module 7 : backtesting point-in-time.

« Si j'avais utilisé ce scanner il y a N ans, qu'aurait-il sélectionné et
avec quel résultat ? »

Garanties contre le biais d'anticipation :
  * fondamentaux : uniquement les comptes DÉPOSÉS à la SEC avant la date de
    sélection (date « filed » de chaque fait XBRL, + délai configurable) ;
  * cours : uniquement jusqu'à la date de sélection ; capitalisation =
    cours réellement coté à l'époque x nombre d'actions publié à l'époque ;
  * thèmes : détectés à partir du seul libellé d'industrie (la description
    actuelle d'une société mentionne ses succès récents : biaisée) ;
  * rendements : cours ajustés des dividendes et des splits (rendement total),
    dilution intégrée via le nombre d'actions ;
  * sociétés radiées : si l'historique de cours s'arrête pendant la période
    de détention, règle prudente (chute avant radiation => perte totale,
    sinon sortie au dernier cours, cas typique d'une acquisition).

Limite connue et mesurée : les sources gratuites ne fournissent pas les cours
des sociétés disparues. Le rapport indique le taux de couverture de l'univers
historique (sociétés de l'époque présentes dans la base) pour quantifier ce
biais du survivant résiduel. Des historiques de sociétés radiées peuvent être
importés (voir `import_delisted_prices`).
"""
from __future__ import annotations

import json
import logging
import math
from datetime import date

import numpy as np
import pandas as pd

from .analysis.features import market_cap_at
from .collect.http import HttpClient
from .collect.universe import FRAMES_URL
from .pipeline import Context, analyze_company, clean_json, score_universe
from .storage import now_iso

log = logging.getLogger("scanner.backtest")


def rebalance_dates(bcfg: dict) -> list[np.datetime64]:
    today = np.datetime64(date.today().isoformat())
    if bcfg.get("dates"):  # dates explicites (ex. mensuelles)
        return sorted(np.datetime64(str(d)[:10]) for d in bcfg["dates"] if np.datetime64(str(d)[:10]) < today)
    if bcfg.get("rebalance") == "monthly":
        out = [np.datetime64(f"{y}-{m:02d}-01") for y in range(int(bcfg.get("start_year", 2012)),
                                                               int(bcfg.get("end_year", date.today().year)) + 1)
               for m in range(1, 13)]
        return [d for d in out if d < today]
    out = []
    m = int(bcfg.get("rebalance_month", 4))
    end = min(int(bcfg.get("end_year", date.today().year)), date.today().year)
    for y in range(int(bcfg.get("start_year", 2012)), end + 1):
        out.append(np.datetime64(f"{y}-{m:02d}-01"))
        if bcfg.get("rebalance") == "semiannual":
            mm = (m + 5) % 12 + 1
            yy = y + (1 if m + 6 > 12 else 0)
            out.append(np.datetime64(f"{yy}-{mm:02d}-01"))
    today = np.datetime64(date.today().isoformat())
    return sorted(d for d in out if d < today)


def _price_at(px, d):
    i = px.idx(d)
    return (float(px.adj[i]), px.dates[i]) if i >= 0 else (None, None)


def holding_return(px, d0, d1, rule: str = "conservative") -> tuple[float | None, str]:
    """Rendement total entre d0 et d1 ; gère les radiations en cours de période."""
    p0, _ = _price_at(px, d0)
    if p0 is None:
        return None, "no_price"
    last = px.dates[-1]
    if last >= d1 - np.timedelta64(7, "D"):
        p1, _ = _price_at(px, d1)
        return p1 / p0 - 1, "ok"
    # données récentes manquantes (trou de quelques jours chez Yahoo) : pas une radiation
    today = np.datetime64(date.today().isoformat())
    if (today - last).astype(int) <= 30:
        return float(px.adj[-1]) / p0 - 1, "last_price"
    # radiation / fin de cotation pendant la période
    i_last = len(px) - 1
    p_last = float(px.adj[i_last])
    j = px.idx(last - np.timedelta64(120, "D"))
    collapse = j >= 0 and px.adj[j] > 0 and p_last / px.adj[j] < 0.5
    if rule == "conservative" and (collapse or px.unadj[i_last] < 1.0):
        return -1.0, "delisted_loss"
    return p_last / p0 - 1, "delisted_exit"


def _monthly_values(px, d0, d1) -> pd.Series:
    p0, _ = _price_at(px, d0)
    if p0 is None:
        return pd.Series(dtype=float)
    months = pd.date_range(pd.Timestamp(d0), pd.Timestamp(d1), freq="MS")
    vals = []
    for m in months:
        md = np.datetime64(m.date())
        if md > px.dates[-1]:
            vals.append(np.nan)
        else:
            vals.append(px.adj[px.idx(md)] / p0)
    s = pd.Series(vals, index=months).ffill()
    return s


def coverage_ratio(http: HttpClient, year: int, our_ciks: set[int], min_revenue: float = 5e8) -> dict | None:
    """Part des sociétés de l'époque (CA > seuil, tous déposants SEC, y compris
    disparues depuis) qui sont présentes dans notre base."""
    ciks = set()
    for concept in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"):
        j = http.get_json(FRAMES_URL.format(tax="us-gaap", concept=concept, unit="USD", period=f"CY{year}"))
        for row in (j or {}).get("data", []):
            if row.get("val", 0) >= min_revenue:
                ciks.add(int(row["cik"]))
    if not ciks:
        return None
    present = len(ciks & our_ciks)
    return {"year": year, "filers": len(ciks), "present": present, "ratio": present / len(ciks)}


def run_backtest(ctx: Context, params: dict | None = None, progress=None, http: HttpClient | None = None) -> dict:
    cfg = ctx.cfg
    b = {**cfg["backtest"], **(params or {})}
    dates = rebalance_dates(b)
    if not dates:
        raise ValueError("Aucune date de rebalancement")
    top_n = int(b.get("top_n", 20))
    min_cap = float(b.get("min_market_cap", 1e9))
    select_mode = b.get("selection", "score")  # score | opportunities | profile:X
    track = [t.upper() for t in b.get("track_tickers", [])]
    comp = ctx.store.companies_df(active_only=False)
    comp = comp[comp["source"] == "sec"]  # comptes datés indispensables
    companies = {r["ticker"]: r for r in comp.to_dict("records")}
    log.info("Backtest : %d sociétés candidates, %d dates", len(companies), len(dates))

    # Chargement unique (cache)
    loaded = {}
    for i, (t, c) in enumerate(companies.items()):
        f = ctx.fundamentals(c, cache=True)
        px = ctx.prices(t, cache=True)
        if f is not None and px is not None and len(px) > 20:
            # thèmes sans biais : libellé d'industrie uniquement
            c = dict(c)
            if b.get("theme_mode", "industry_only") == "industry_only":
                c["summary"] = None
            loaded[t] = (c, f, px)
        if progress and i % 100 == 0:
            progress(i, len(companies), "Chargement des données")

    bench_px = {name: ctx.prices(tk, cache=True) for name, tk in b["benchmarks"].items()}
    periods, picks_all, rankings_tracked = [], [], []
    equity = pd.Series(dtype=float)
    bench_eq = {k: pd.Series(dtype=float) for k in bench_px}
    nav, bnav = 1.0, {k: 1.0 for k in bench_px}
    universe_sizes = []
    rule = b.get("delisting_rule", "conservative")

    for di, d in enumerate(dates):
        d_next = dates[di + 1] if di + 1 < len(dates) else np.datetime64(date.today().isoformat())
        analyses = {}
        for t, (c, f, px) in loaded.items():
            if px.first_date > d or px.dates[-1] < d - np.timedelta64(10, "D"):
                continue
            mc = market_cap_at(f, px, d, float(ctx.adr_factors.get(t, 1.0)))
            if not mc or mc < min_cap:
                continue
            try:
                a = analyze_company(ctx, c, d, live=None, f=f, px=px, with_history=True)
            except Exception:  # noqa: BLE001
                continue
            if a and a["features"].get("revenue"):
                analyses[t] = a
        scored = score_universe(ctx, analyses, comp)
        ranked = sorted(scored, key=lambda t: scored[t]["score"]["global"], reverse=True)
        universe_sizes.append({"date": str(d), "n": len(ranked)})
        rank_of = {t: i + 1 for i, t in enumerate(ranked)}
        # rang au sein de chaque profil (ex. rang parmi les « Retournement »)
        prof_rank: dict[tuple[str, str], tuple[int, int]] = {}
        def profile_key(t, code):  # le profil F se classe sur le score de retournement
            sc_ = scored[t]["score"]
            return (sc_.get("turnaround") or 0) if code == "F" else sc_["global"]

        for code in "ABCDEF":
            members = sorted((t for t in ranked if any(p["code"] == code for p in scored[t]["profiles"])),
                             key=lambda t, c=code: profile_key(t, c), reverse=True)
            for i, t in enumerate(members):
                prof_rank[(t, code)] = (i + 1, len(members))
        for t in track:
            if t in scored:
                s = scored[t]
                ft = analyses[t]["features"]
                rankings_tracked.append({
                    "date": str(d), "ticker": t, "rang": rank_of[t], "sur": len(ranked),
                    "percentile": round(1 - (rank_of[t] - 1) / max(1, len(ranked)), 3),
                    "score": s["score"]["global"], "score_retournement": s["score"].get("turnaround"),
                    "profils": ",".join(p["code"] for p in s["profiles"]),
                    "opportunite": s["opportunity"], "selectionne": rank_of[t] <= top_n,
                    "rang_dans_profil": "; ".join(f"{p['code']}: {prof_rank[(t, p['code'])][0]}/{prof_rank[(t, p['code'])][1]}"
                                                 for p in s["profiles"]) or None,
                    "pourquoi_profils": [p["why"] for p in s["profiles"]],
                    **{k: s["score"]["subscores"].get(k) for k in ("quality", "strength", "valuation", "growth",
                                                                    "potential", "moat", "risk")},
                    "drawdown": ft.get("dd_ath"), "ps": ft.get("ps"), "revenue_growth_1y": ft.get("revenue_growth_1y"),
                    "diagnostic": analyses[t]["diagnosis"].get("label"),
                    "explication": s["score"]["explanation"][:6],
                })
            else:
                rankings_tracked.append({"date": str(d), "ticker": t, "rang": None, "sur": len(ranked),
                                         "raison": "hors univers à cette date (capitalisation < seuil ou données absentes)"})
        if select_mode == "opportunities":
            pool = [t for t in ranked if scored[t]["opportunity"]]
        elif select_mode.startswith("profile:"):
            code = select_mode.split(":", 1)[1]
            pool = sorted((t for t in ranked if any(p["code"] == code for p in scored[t]["profiles"])),
                          key=lambda t: profile_key(t, code), reverse=True)
        else:
            pool = ranked
        sel = pool[:top_n]
        # Rendements de la période
        rets, curves = [], []
        for t in sel:
            px = loaded[t][2]
            r, status = holding_return(px, d, d_next, rule)
            if r is None:
                continue
            rets.append(r)
            mv = _monthly_values(px, d, d_next)
            if status == "delisted_loss":
                mv = mv.fillna(0.0)
            curves.append(mv)
            fwd = {}
            for h in (3, 5, 10):
                d_h = d + np.timedelta64(int(365.25 * h), "D")
                if d_h <= np.datetime64(date.today().isoformat()):
                    rr, _ = holding_return(px, d, d_h, rule)
                    fwd[f"fwd_{h}y"] = rr
                    bpx = bench_px.get("S&P 500")
                    if bpx is not None:
                        br, _ = holding_return(bpx, d, d_h)
                        fwd[f"spy_{h}y"] = br
            ft = analyses[t]["features"]
            picks_all.append({"date": str(d), "ticker": t, "rang": rank_of[t], "score": scored[t]["score"]["global"],
                              "profils": ",".join(p["code"] for p in scored[t]["profiles"]),
                              "market_cap": ft.get("market_cap"), "period_return": r, "status": status, **fwd})
        port_r = float(np.mean(rets)) if rets else 0.0
        if curves:
            pc = pd.concat(curves, axis=1).mean(axis=1)
        else:  # aucune société sélectionnée : portefeuille en liquidités sur la période
            pc = pd.Series(1.0, index=pd.date_range(pd.Timestamp(d), pd.Timestamp(d_next), freq="MS"))
        equity = pd.concat([equity, pc * nav]) if not equity.empty else pc * nav
        nav *= 1 + port_r
        per = {"date": str(d), "end": str(d_next), "n_universe": len(ranked), "n_selected": len(sel),
               "portfolio": port_r}
        for name, bpx in bench_px.items():
            if bpx is None:
                continue
            br, _ = holding_return(bpx, d, d_next)
            per[name] = br
            if br is not None:
                mv = _monthly_values(bpx, d, d_next)
                bench_eq[name] = pd.concat([bench_eq[name], mv * bnav[name]]) if not bench_eq[name].empty else mv * bnav[name]
                bnav[name] *= 1 + br
        periods.append(per)
        if progress:
            progress(di + 1, len(dates), f"Période {str(d)[:7]} : {len(ranked)} sociétés, rendement {port_r * 100:+.1f} %")

    years = (pd.Timestamp(str(dates[-1])) - pd.Timestamp(str(dates[0]))).days / 365.25
    years = max(years + ((pd.Timestamp.today() - pd.Timestamp(str(dates[-1]))).days / 365.25), 0.1)

    def stats(curve: pd.Series, final_nav: float) -> dict:
        curve = curve[~curve.index.duplicated(keep="last")].dropna()
        mdd = float((1 - curve / curve.cummax()).max()) if len(curve) else None
        rets = curve.pct_change().dropna()
        vol = float(rets.std() * math.sqrt(12)) if len(rets) > 2 else None
        cagr = final_nav ** (1 / years) - 1 if final_nav > 0 else -1.0
        return {"cagr": cagr, "total_return": final_nav - 1, "max_drawdown": mdd, "volatility": vol,
                "sharpe": (cagr - 0.02) / vol if vol else None}

    picks = pd.DataFrame(picks_all)
    summary = {"Stratégie": stats(equity, nav)}
    for k in bench_px:
        if not bench_eq[k].empty:
            summary[k] = stats(bench_eq[k], bnav[k])
    hit = {}
    if not picks.empty:
        hit["periodes_battant_sp500"] = float(np.mean([p["portfolio"] > (p.get("S&P 500") or 0) for p in periods]))
        hit["lignes_positives"] = float((picks["period_return"] > 0).mean())
        for h in (3, 5, 10):
            col = f"fwd_{h}y"
            if col in picks:
                v = picks[[col, f"spy_{h}y"]].dropna()
                if len(v):
                    hit[f"taux_reussite_{h}y_vs_sp500"] = float((v[col] > v[f"spy_{h}y"]).mean())
                    hit[f"n_x2_{h}y"] = int((v[col] >= 1).sum())
                    hit[f"n_x5_{h}y"] = int((v[col] >= 4).sum())
                    hit[f"n_x10_{h}y"] = int((v[col] >= 9).sum())
                    hit[f"n_evalues_{h}y"] = int(len(v))
        hit["radiations_perte_totale"] = int((picks["status"] == "delisted_loss").sum())

    cov = []
    if http is not None and b.get("measure_coverage", True):
        our = {int(c["cik"]) for c, _, _ in loaded.values() if c.get("cik")}
        for d in dates[:: max(1, len(dates) // 5)]:
            r = coverage_ratio(http, int(str(d)[:4]) - 1, our)
            if r:
                cov.append(r)

    tracked_focus = [r for r in rankings_tracked if int(r["date"][:4]) in set(int(y) for y in b.get("track_years", []))]
    result = {
        "params": {k: v for k, v in b.items() if k not in ("benchmarks",)},
        "dates": [str(d) for d in dates],
        "summary": summary,
        "hit_stats": hit,
        "periods": periods,
        "picks": picks.to_dict("records") if not picks.empty else [],
        "equity": {"Stratégie": {str(k.date()): float(v) for k, v in equity[~equity.index.duplicated(keep="last")].items()}}
                  | {k: {str(i.date()): float(v) for i, v in s[~s.index.duplicated(keep="last")].items()}
                     for k, s in bench_eq.items() if not s.empty},
        "tracked": rankings_tracked,
        "tracked_focus": tracked_focus,
        "universe_sizes": universe_sizes,
        "coverage": cov,
        "warnings": [
            "Univers = sociétés présentes aujourd'hui dans la base + cas d'échecs connus ; les sociétés radiées "
            "sans historique de cours ne peuvent pas être sélectionnées (voir taux de couverture).",
            "Secteur et industrie : classification actuelle (faible biais).",
            "Thèmes détectés sur le libellé d'industrie uniquement (pas sur la description actuelle).",
            "Estimations d'analystes absentes du backtest (pas d'historique gratuit) : scores légèrement différents du direct.",
        ],
    }
    result = clean_json(result)
    cur = ctx.store.execute("INSERT INTO backtests(created_at, params_json, results_json) VALUES(?,?,?)",
                            (now_iso(), json.dumps(clean_json(result["params"]), default=str),
                             json.dumps(result, default=str)))
    result["id"] = cur.lastrowid
    return result


def import_delisted_prices(ctx: Context, csv_path: str, ticker: str, cik: int | None = None, name: str = "") -> None:
    """Importe l'historique d'une société radiée (CSV : date, close[, adj_close])
    pour réduire le biais du survivant."""
    df = pd.read_csv(csv_path, parse_dates=["date"]).set_index("date").sort_index()
    df["adj_close"] = df.get("adj_close", df["close"])
    for c in ("split", "dividend", "volume"):
        df[c] = 0.0
    ctx.store.save_prices(ticker.upper(), df[["close", "adj_close", "split", "dividend", "volume"]])
    ctx.store.upsert_companies([{"ticker": ticker.upper(), "cik": cik, "name": name or ticker, "source": "sec",
                                 "active": 0, "exchange": "DELISTED"}])


def list_backtests(ctx: Context) -> pd.DataFrame:
    return ctx.store.query_df("SELECT id, created_at, params_json FROM backtests ORDER BY id DESC")


def load_backtest(ctx: Context, bid: int) -> dict | None:
    rows = ctx.store.query("SELECT results_json FROM backtests WHERE id=?", (bid,))
    return json.loads(rows[0]["results_json"]) if rows else None
