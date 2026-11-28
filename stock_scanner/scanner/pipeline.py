"""Orchestration de l'analyse complète (« un clic ») :

 1. Univers (SEC + indices + international)
 2. Prix (Yahoo) + taux de change + indices de référence
 3. Pré-filtre de capitalisation
 4. Fondamentaux (SEC / Yahoo), métadonnées (secteur, pays, description)
 5. Analyse financière, valorisation, thèmes, diagnostic des baisses
 6. Enrichissement des meilleurs candidats (estimations des analystes)
 7. Scoring relatif aux concurrents, profils, scénarios
 8. Sauvegarde, détection des changements, alertes
"""
from __future__ import annotations

import json
import logging
import math
import time
import traceback
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from .analysis.features import compute_features, drop_snapshot
from .analysis.fundamentals import Fundamentals
from .analysis.prices import PriceSeries
from .analysis.qualitative import catalysts, detect_themes, diagnose_drop, rebound_reasons, risk_list
from .analysis.scenarios import (build_scenarios, compute_base_rates, potential_label, reverse_engineer)
from .cleaning import build_fact_arrays, clean_prices
from .collect import prices as cprices
from .collect import sec as csec
from .collect import universe as cuniverse
from .collect import yahoo as cyahoo
from .collect.http import HttpClient
from .config import load_config, resolve_path
from .detection import classify_profiles, is_opportunity
from .logging_setup import setup_logging
from .scoring import add_cross_sectional, score_company
from .storage import Storage, now_iso

log = logging.getLogger("scanner.pipeline")


def _jsonable(o):
    if isinstance(o, (np.floating,)):
        v = float(o)
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, np.datetime64):
        return str(o)
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    return str(o)


def clean_json(obj):
    """Remplace NaN/inf par None (récursif) pour un JSON valide."""
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, (np.floating, np.integer, np.bool_, np.datetime64)):
        return _jsonable(obj)
    return obj


@dataclass
class Context:
    cfg: dict
    store: Storage
    fx: cyahoo.FxConverter
    adr_factors: dict = field(default_factory=dict)
    base_rates: dict | None = None
    largest_mcap: float | None = None
    _fund_cache: dict = field(default_factory=dict)
    _px_cache: dict = field(default_factory=dict)

    def fundamentals(self, company: dict, cache: bool = False) -> Fundamentals | None:
        key = f"CIK{int(company['cik']):010d}" if company.get("cik") and company.get("source") == "sec" else f"YF:{company['ticker']}"
        if cache and key in self._fund_cache:
            return self._fund_cache[key]
        payload = self.store.load_fundamentals(key)
        f = Fundamentals(build_fact_arrays(payload, self.fx), self.cfg["backtest"].get("filing_lag_days", 0)) if payload else None
        if cache:
            self._fund_cache[key] = f
        return f

    def prices(self, ticker: str, cache: bool = False) -> PriceSeries | None:
        if cache and ticker in self._px_cache:
            return self._px_cache[ticker]
        df = clean_prices(self.store.load_prices(ticker))
        px = PriceSeries(df) if df is not None else None
        if cache:
            self._px_cache[ticker] = px
        return px


def make_context(cfg: dict | None = None) -> Context:
    cfg = cfg or load_config()
    store = Storage(resolve_path(cfg["general"]["db_path"]))
    ctx = Context(cfg=cfg, store=store, fx=cyahoo.FxConverter(store))
    ctx.adr_factors = store.kv_get("adr_factors", {}) or {}
    ctx.base_rates = store.kv_get("base_rates")
    ctx.largest_mcap = store.kv_get("largest_mcap")
    return ctx


class Progress:
    def __init__(self, store: Storage):
        self.store = store
        self.stage = ""
        self._last = 0.0

    def set_stage(self, stage: str, msg: str = ""):
        self.stage = stage
        log.info("== %s %s", stage, msg)
        self.store.kv_set("pipeline_status", {"stage": stage, "done": 0, "total": 0, "message": msg,
                                              "updated": now_iso(), "running": True})

    def __call__(self, done: int, total: int, msg: str = ""):
        now = time.time()
        if now - self._last < 1.0 and done < total:
            return
        self._last = now
        self.store.kv_set("pipeline_status", {"stage": self.stage, "done": done, "total": total, "message": msg,
                                              "updated": now_iso(), "running": True})


# ---------------------------------------------------------------- analyse
def analyze_company(ctx: Context, company: dict, as_of, live: dict | None = None, f: Fundamentals | None = None,
                    px: PriceSeries | None = None, with_history: bool = True) -> dict | None:
    """Calcule features + thèmes + diagnostic pour une société à une date."""
    t = company["ticker"]
    f = f or ctx.fundamentals(company)
    px = px or ctx.prices(t)
    if f is None or px is None:
        return None
    adr = float(ctx.adr_factors.get(t, 1.0))
    ft = compute_features(f, px, as_of, adr, live=live, vcfg=ctx.cfg.get("valuation_model"), with_history=with_history)
    if ft.get("stale_price") or "price" not in ft:
        return None
    ft["ticker"] = t
    ft["sector"] = company.get("sector")
    ft["industry"] = company.get("industry")
    ft["country"] = company.get("country")
    th = detect_themes(company.get("summary"), company.get("industry"), company.get("sector"), ctx.cfg.get("themes"))
    ft["theme_tailwind"] = th["tailwind"]
    snap = None
    if (ft.get("dd_ath") or 0) >= 0.2 and ft.get("ath_date"):
        snap = drop_snapshot(f, px, ft["ath_date"], adr)
    diag = diagnose_drop(ft, snap, ctx.cfg, company.get("sector"), company.get("industry"))
    ft["structural_flag"] = bool(diag.get("is_structural"))
    return {"features": ft, "themes": th, "diagnosis": diag, "snapshot_ath": snap}


def score_universe(ctx: Context, analyses: dict[str, dict], companies: pd.DataFrame) -> dict[str, dict]:
    """Ajoute les indicateurs relatifs aux concurrents puis calcule les scores."""
    if not analyses:
        return {}
    rows = []
    for t, a in analyses.items():
        ft = a["features"]
        rows.append({"ticker": t, "industry": ft.get("industry"), "sector": ft.get("sector"),
                     "revenue": ft.get("revenue"), "rnd": ft.get("rnd"), "ev_sales": ft.get("ev_sales")})
    cs = add_cross_sectional(pd.DataFrame(rows)).set_index("ticker")
    out = {}
    for t, a in analyses.items():
        ft = a["features"]
        for k in ("industry_rank_pct", "rnd_scale_pct", "peer_ev_sales_pct", "peer_group", "peer_count"):
            v = cs.at[t, k] if t in cs.index else None
            ft[k] = None if (v is None or (isinstance(v, float) and math.isnan(v))) else v
        if (ft.get("peer_count") or 0) < 4:
            ft["industry_rank_pct"] = ft["peer_ev_sales_pct"] = ft["rnd_scale_pct"] = None
        if not ft.get("rnd"):
            ft["rnd_scale_pct"] = None
        sc = score_company(ft, ctx.cfg)
        prof = classify_profiles(ft, sc, a["diagnosis"], ctx.cfg)
        out[t] = {"score": sc, "profiles": prof, "opportunity": is_opportunity(sc, prof, ctx.cfg)}
    return out


def _peers(t: str, analyses: dict, limit: int = 8) -> list[dict]:
    ft = analyses[t]["features"]
    grp = ft.get("peer_group")
    if not grp:
        return []
    mc = ft.get("market_cap") or 1
    cands = [(u, a["features"]) for u, a in analyses.items() if u != t and a["features"].get("peer_group") == grp]
    cands.sort(key=lambda x: abs(math.log((x[1].get("market_cap") or 1) / mc)))
    keys = ["market_cap", "revenue", "revenue_growth_1y", "revenue_cagr_3y", "gross_margin", "op_margin", "ps",
            "ev_sales", "pe", "ev_ebitda", "dd_ath", "roic"]
    return [{"ticker": u, **{k: f.get(k) for k in keys}} for u, f in cands[:limit]]


# ------------------------------------------------------------- étapes data
def step_universe(ctx: Context, http: HttpClient, prog: Progress) -> pd.DataFrame:
    prog.set_stage("Univers", "Liste des sociétés cotées (SEC) et indices")
    uni = cuniverse.build_universe(ctx.cfg, http)
    existing = ctx.store.companies_df(active_only=False)
    keep_cols = set(existing.columns) if not existing.empty else set()
    recs = uni.to_dict("records")
    for r in recs:
        r["cik"] = int(r["cik"]) if r.get("cik") is not None and not (isinstance(r["cik"], float) and math.isnan(r["cik"])) else None
        if "name" in r and r["name"] is None:
            r.pop("name")
    ctx.store.upsert_companies(recs)
    _ = keep_cols
    return uni


def step_prices(ctx: Context, tickers: list[str], prog: Progress, force: bool = False):
    c = ctx.cfg["collect"]
    prog.set_stage("Prix", f"{len(tickers)} historiques de cours")
    bench = list(ctx.cfg["backtest"]["benchmarks"].values())
    cprices.update_prices(ctx.store, list(dict.fromkeys(tickers + bench)), c["price_batch_size"],
                          c["price_refresh_days"], progress=prog, force=force)


def step_prefilter(ctx: Context, uni: pd.DataFrame, http: HttpClient, prog: Progress) -> pd.DataFrame:
    """Capitalisation estimée = nombre d'actions (SEC frames) x dernier cours."""
    prog.set_stage("Pré-filtre", "Estimation des capitalisations")
    shares = cuniverse.fetch_shares_frame(http)
    ucfg = ctx.cfg["universe"]
    min_cap = ucfg.get("min_market_cap", 3e8)
    comp = ctx.store.companies_df(active_only=False).set_index("ticker")
    caps, keep = {}, []
    for _, r in uni.iterrows():
        t = r["ticker"]
        df = ctx.store.load_prices(t)
        if df is None or df.empty or (pd.Timestamp.today() - df.index[-1]).days > 15:
            continue
        price = float(df["close"].iloc[-1])
        cap = None
        if r["source"] == "sec" and r["cik"] is not None and int(r["cik"]) in shares.index:
            cap = price * float(shares.loc[int(r["cik"])])
        if cap is None and t in comp.index and comp.at[t, "est_market_cap"]:
            cap = float(comp.at[t, "est_market_cap"])
        caps[t] = cap
        forced = bool(r.get("in_sp500") or r.get("in_ndx") or r.get("is_failure_case") or r["source"] == "yahoo")
        if forced or cap is None or cap >= min_cap * 0.7:  # marge : le filtre définitif se fait après
            keep.append(t)
    sel = uni[uni["ticker"].isin(keep)].copy()
    sel["est_cap"] = sel["ticker"].map(caps)
    sel = sel.sort_values("est_cap", ascending=False, na_position="last")
    if ucfg.get("max_companies"):
        forced = sel[(sel.in_sp500 == 1) | (sel.in_ndx == 1) | (sel.is_failure_case == 1) | (sel.source == "yahoo")]
        rest = sel.drop(forced.index).head(max(0, int(ucfg["max_companies"]) - len(forced)))
        sel = pd.concat([forced, rest]) if int(ucfg["max_companies"]) > len(forced) else forced.head(int(ucfg["max_companies"]))
    ctx.store.execute("UPDATE companies SET active=0")
    ctx.store.executemany("UPDATE companies SET active=1, est_market_cap=COALESCE(?, est_market_cap) WHERE ticker=?",
                          [(None if (v is None or (isinstance(v, float) and math.isnan(v))) else float(v), t)
                           for t, v in zip(sel["ticker"], sel["est_cap"])])
    log.info("Pré-filtre : %d sociétés retenues sur %d", len(sel), len(uni))
    return sel


def step_fundamentals(ctx: Context, sel: pd.DataFrame, http: HttpClient, prog: Progress, force: bool = False):
    c = ctx.cfg["collect"]
    ciks = [int(x) for x in sel.loc[sel.source == "sec", "cik"].dropna().unique()]
    prog.set_stage("Fondamentaux", f"Comptes SEC de {len(ciks)} sociétés")
    csec.update_fundamentals(ctx.store, http, ciks, c["fundamentals_refresh_days"], c["threads"], prog, force)
    yf_t = sel.loc[sel.source == "yahoo", "ticker"].tolist()
    if yf_t:
        prog.set_stage("Fondamentaux", f"Comptes Yahoo de {len(yf_t)} sociétés internationales")
        cyahoo.update_yahoo_fundamentals(ctx.store, yf_t, c["fundamentals_refresh_days"])


def step_info(ctx: Context, sel: pd.DataFrame, prog: Progress):
    c = ctx.cfg["collect"]
    prog.set_stage("Métadonnées", "Secteur, pays, description d'activité, valorisation (Yahoo)")
    cyahoo.update_info(ctx.store, sel["ticker"].tolist(), c["info_refresh_days"], threads=3, progress=prog)
    # devises des comptes et des cours -> taux de change
    curs = set(ctx.store.fundamentals_meta()["currency"].dropna().unique())
    comp = ctx.store.companies_df()
    curs |= set(comp["currency"].dropna().unique())
    for js in comp["info_json"].dropna():
        try:
            fc = json.loads(js).get("financialCurrency")
            if fc:
                curs.add(fc)
        except (TypeError, ValueError):
            pass
    curs = {("GBP" if c_ == "GBp" else c_) for c_ in curs}
    prog.set_stage("Taux de change", ", ".join(sorted(curs - {"USD"})))
    cyahoo.update_fx(ctx.store, curs)
    ctx.fx = cyahoo.FxConverter(ctx.store)


def step_base_rates(ctx: Context, prog: Progress):
    """Taux de base empiriques de croissance du CA (toute la base)."""
    prog.set_stage("Taux de base", "Distribution historique des croissances de CA")
    keys = ctx.store.fundamentals_meta()["key"].tolist()
    series = []
    today = np.datetime64(date.today().isoformat())
    for k in keys:
        p = ctx.store.load_fundamentals(k)
        if not p:
            continue
        f = Fundamentals(build_fact_arrays(p, ctx.fx))
        ann = f.annual("revenue", today)
        s = [(int(str(e)[:4]), v) for e, v in ann]
        dedup = dict(s)
        if len(dedup) >= 6:
            series.append(sorted(dedup.items()))
    br = compute_base_rates(series)
    ctx.store.kv_set("base_rates", br)
    ctx.base_rates = br


# ------------------------------------------------------------ analyse live
def _live_info(company: dict, estimates: dict | None) -> dict:
    info = {}
    if company.get("info_json"):
        try:
            info = json.loads(company["info_json"]) or {}
        except (TypeError, ValueError):
            info = {}
    if estimates:
        info = {**info, **estimates}
    # Conversion de la capitalisation Yahoo si cotée hors USD
    cur = info.get("currency")
    if info.get("marketCap") and cur and cur != "USD":
        info["_mcap_currency"] = cur
    return info


def run_analysis(ctx: Context, prog: Progress | None = None, enrich_top: int = 300, fetch_estimates: bool = True) -> int:
    """Analyse et score toutes les sociétés actives. Retourne run_id."""
    prog = prog or Progress(ctx.store)
    run_id = ctx.store.start_run()
    today = date.today().isoformat()
    comp = ctx.store.companies_df()
    companies = {r["ticker"]: r for r in comp.to_dict("records")}
    min_cap = ctx.cfg["universe"].get("min_market_cap", 3e8)
    analyses: dict[str, dict] = {}
    errors = 0
    prog.set_stage("Analyse", f"{len(companies)} sociétés")

    def live_for(t):
        est = ctx.store.kv_get(f"estimates:{t}")
        info = _live_info(companies[t], est)
        cur = info.get("currency")
        if info.get("marketCap") and cur and cur != "USD":
            rate = ctx.fx.rate("GBP" if cur == "GBp" else cur, today)
            info["marketCap"] = info["marketCap"] * rate * (0.01 if cur == "GBp" else 1) if rate else None
        return info

    # Facteurs ADR / multi-classes : capi Yahoo vs cours x actions SEC
    adr = {}
    for i, (t, c) in enumerate(companies.items()):
        try:
            info = live_for(t)
            f = ctx.fundamentals(c)
            px = ctx.prices(t)
            if f is None or px is None:
                continue
            if info.get("marketCap"):
                sh = f.shares(np.datetime64(today))
                if sh:
                    # ADR (1 ADR = n actions), classes multiples, ou cotation en devise locale (Yahoo)
                    fac = info["marketCap"] / (px.unadj[-1] * sh)
                    lo, hi = (0.02, 50) if c.get("source") == "sec" else (1e-6, 1e6)
                    if lo < fac < hi and not (0.85 < fac < 1.15):
                        adr[t] = round(fac, 6)
            ctx.adr_factors[t] = adr.get(t, 1.0)
            a = analyze_company(ctx, c, today, live=info, f=f, px=px)
            if a is None:
                continue
            a["_f"] = f
            a["_px"] = px
            analyses[t] = a
        except Exception:  # noqa: BLE001
            errors += 1
            log.warning("Analyse %s impossible :\n%s", t, traceback.format_exc(limit=3))
        prog(i + 1, len(companies), f"{len(analyses)} analysées, {errors} erreurs")
    ctx.store.kv_set("adr_factors", adr)
    caps = [a["features"].get("market_cap") or 0 for a in analyses.values()]
    ctx.largest_mcap = max(caps) if caps else None
    ctx.store.kv_set("largest_mcap", ctx.largest_mcap)

    # Filtre de capitalisation définitif (hors indices / cas d'étude)
    def keep(t):
        c = companies[t]
        mc = analyses[t]["features"].get("market_cap") or 0
        return mc >= min_cap or c.get("in_sp500") or c.get("in_ndx") or c.get("is_failure_case")

    analyses = {t: a for t, a in analyses.items() if keep(t)}
    scored = score_universe(ctx, analyses, comp)

    # Enrichissement : estimations des analystes pour les meilleurs candidats
    if fetch_estimates and enrich_top:
        wl = {r["ticker"] for r in ctx.store.query("SELECT ticker FROM watchlist")}
        top = sorted(scored, key=lambda t: scored[t]["score"]["global"], reverse=True)[:enrich_top]
        todo = list(dict.fromkeys(top + [t for t in wl if t in analyses]))
        prog.set_stage("Estimations", f"Consensus des analystes pour {len(todo)} candidats")
        cyahoo.update_estimates(ctx.store, todo, threads=3, progress=prog)
        for t in todo:
            try:
                a = analyze_company(ctx, companies[t], today, live=live_for(t), f=analyses[t]["_f"], px=analyses[t]["_px"])
                if a:
                    a["_f"], a["_px"] = analyses[t]["_f"], analyses[t]["_px"]
                    analyses[t] = a
            except Exception:  # noqa: BLE001
                log.warning("Ré-analyse %s impossible", t)
        scored = score_universe(ctx, analyses, comp)

    prog.set_stage("Scénarios", "Scénarios 5/10/15 ans et sauvegarde")
    from .watchlist import convictions, personal_score
    conv = convictions(ctx.store)
    rows = []
    n_opp = 0
    for i, (t, a) in enumerate(analyses.items()):
        ft, sc = a["features"], scored[t]["score"]
        try:
            scen = build_scenarios(ft, a["themes"]["tailwind"], ctx.cfg, ctx.largest_mcap)
            rev_eng = reverse_engineer(ft, scen, ctx.cfg, ctx.base_rates, ctx.largest_mcap)
        except Exception:  # noqa: BLE001
            scen, rev_eng = None, []
        f, px = a["_f"], a["_px"]
        details = {
            "features": ft, "themes": a["themes"], "diagnosis": a["diagnosis"], "snapshot_ath": a["snapshot_ath"],
            "score": sc, "profiles": scored[t]["profiles"], "scenarios": scen, "reverse_engineering": rev_eng,
            "rebound_reasons": rebound_reasons(ft, a["diagnosis"], a["themes"]),
            "catalysts": catalysts(ft, a["themes"]),
            "risks": risk_list(ft, a["diagnosis"], ft.get("sector"), ctx.cfg),
            "peers": _peers(t, analyses),
            "annual": f.annual_table(np.datetime64(today)),
            "valuation_history": valuation_history(f, px, today, ctx.adr_factors.get(t, 1.0)),
        }
        c_ = conv.get(t)
        p_score = personal_score(sc["global"], c_, ctx.cfg)
        details["conviction"] = {"note": c_, "personal_score": p_score,
                                 "points_per_level": ctx.cfg["scoring"].get("conviction_points_per_level", 4)}
        opp = scored[t]["opportunity"]
        n_opp += int(opp)
        rows.append({
            "run_id": run_id, "ticker": t, "as_of": today, "global_score": sc["global"],
            **{k: sc["subscores"].get(k) for k in ("quality", "strength", "valuation", "growth", "potential", "moat",
                                                   "discount", "catalysts", "risk")},
            "coverage": sc["data_coverage"], "is_opportunity": int(opp),
            "profiles": ",".join(p["code"] for p in scored[t]["profiles"]),
            "risk_level": sc["risk_level"], "potential_label": potential_label(scen),
            "market_cap": ft.get("market_cap"), "price": ft.get("price"), "drawdown": ft.get("dd_ath"),
            "revenue_growth": ft.get("revenue_growth_1y"), "ev_sales": ft.get("ev_sales"), "pe": ft.get("pe"),
            "personal_score": p_score, "conviction": c_, "turnaround": sc.get("turnaround"),
            "details_json": json.dumps(clean_json(details), default=_jsonable),
        })
        if len(rows) >= 200:
            ctx.store.save_scores(rows)
            rows = []
        prog(i + 1, len(analyses), "Sauvegarde des résultats")
    if rows:
        ctx.store.save_scores(rows)
    ctx.store.finish_run(run_id, "done", len(companies), len(analyses), n_opp,
                         f"{errors} erreurs d'analyse" if errors else "")
    log.info("Run %d terminé : %d analysées, %d opportunités", run_id, len(analyses), n_opp)
    return run_id


def valuation_history(f: Fundamentals, px: PriceSeries, as_of, adr: float = 1.0, years: int = 15) -> list[dict]:
    from .analysis.features import market_cap_at

    out = []
    end = np.datetime64(str(as_of)[:10])
    for q in range(years * 4, -1, -1):
        t = end - np.timedelta64(int(91.3 * q), "D")
        if px.first_date is None or t < px.first_date:
            continue
        m = market_cap_at(f, px, t, adr)
        r, _ = f.ttm("revenue", t)
        n, _ = f.ttm("net_income", t)
        fc = f.fcf(t)
        e = f.ebitda(t)
        nd = (f.total_debt(t) or 0) - (f.cash_total(t) or 0)
        row = {"date": str(t), "market_cap": m}
        if m:
            row["ps"] = m / r if r and r > 0 else None
            row["pe"] = m / n if n and n > 0 else None
            row["ev_ebitda"] = (m + nd) / e if e and e > 0 else None
            row["ev_fcf"] = (m + nd) / fc if fc and fc > 0 else None
        out.append(row)
    return out


# ----------------------------------------------------------------- complet
def run_full(cfg: dict | None = None, skip_download: bool = False, force: bool = False,
             enrich_top: int = 300) -> int:
    cfg = cfg or load_config()
    setup_logging(resolve_path(cfg["general"]["log_path"]))
    ctx = make_context(cfg)
    prog = Progress(ctx.store)
    http = HttpClient(cfg["general"]["sec_user_agent"], cfg["collect"]["sec_requests_per_second"],
                      cfg["collect"]["max_retries"])
    try:
        if not skip_download:
            uni = step_universe(ctx, http, prog)
            step_prices(ctx, uni["ticker"].tolist(), prog, force)
            sel = step_prefilter(ctx, uni, http, prog)
            step_info(ctx, sel, prog)
            step_fundamentals(ctx, sel, http, prog, force)
            step_base_rates(ctx, prog)
        run_id = run_analysis(ctx, prog, enrich_top=enrich_top, fetch_estimates=not skip_download)
        from .alerts import generate_alerts, dispatch_alerts
        prog.set_stage("Alertes", "Détection des changements")
        new = generate_alerts(ctx.store, cfg, run_id)
        dispatch_alerts(ctx.store, cfg, new)
        ctx.store.kv_set("pipeline_status", {"stage": "Terminé", "done": 1, "total": 1, "running": False,
                                             "message": f"Run {run_id} terminé, {len(new)} alertes", "updated": now_iso()})
        return run_id
    except Exception as exc:
        log.exception("Échec du pipeline")
        ctx.store.kv_set("pipeline_status", {"stage": "Erreur", "running": False, "message": str(exc),
                                             "updated": now_iso(), "done": 0, "total": 0})
        raise
