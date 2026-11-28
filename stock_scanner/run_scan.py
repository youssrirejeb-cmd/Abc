#!/usr/bin/env python3
"""Ligne de commande du scanner.

Exemples :
  python run_scan.py full                 # mise à jour des données + analyse + alertes
  python run_scan.py full --max 300       # test rapide sur 300 sociétés
  python run_scan.py analyze              # ré-analyse sans retélécharger
  python run_scan.py backtest --start 2012 --end 2024 --top 20
  python run_scan.py rank AMD 2015 2017   # rang d'une société dans le backtest
  python run_scan.py study                # gagnants historiques vs échecs
  python run_scan.py simulate --amount 2000 --top 10 --start 2015   # X €/an sur les 10 premiers
  python run_scan.py strategy             # valide la stratégie satellites (2012-2018 / 2019-...)
  python run_scan.py satellites           # les sociétés à acheter aujourd'hui selon la stratégie
  python run_scan.py schedule --every 24  # boucle automatique (toutes les 24 h)
  python run_scan.py watch add NVDA --conviction 5 --note "IA"
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scanner.config import load_config, resolve_path  # noqa: E402
from scanner.logging_setup import setup_logging  # noqa: E402


def _ctx(cfg):
    from scanner.pipeline import make_context
    return make_context(cfg)


def cmd_full(a, cfg):
    from scanner.pipeline import run_full
    if a.max:
        cfg["universe"]["max_companies"] = a.max
    if a.min_cap:
        cfg["universe"]["min_market_cap"] = a.min_cap
    rid = run_full(cfg, force=a.force, enrich_top=a.enrich)
    print(f"Analyse terminée (run {rid}).")
    cmd_top(argparse.Namespace(n=20), cfg)


def cmd_analyze(a, cfg):
    from scanner.pipeline import run_full
    rid = run_full(cfg, skip_download=True)
    print(f"Ré-analyse terminée (run {rid}).")
    cmd_top(argparse.Namespace(n=20), cfg)


def cmd_top(a, cfg):
    import pandas as pd
    ctx = _ctx(cfg)
    df = ctx.store.scores_df()
    if df.empty:
        print("Aucun résultat : lancez d'abord `python run_scan.py full`.")
        return
    df = df.sort_values("global_score", ascending=False).head(a.n)
    pd.set_option("display.width", 200)
    cols = ["ticker", "name", "sector", "global_score", "personal_score", "quality", "valuation", "growth",
            "potential", "risk", "profiles", "drawdown", "potential_label"]
    out = df[cols].copy()
    out["drawdown"] = (out["drawdown"] * 100).round(0)
    out["name"] = out["name"].str[:28]
    print(out.to_string(index=False))


def _print_track(res, years=None):
    import pandas as pd
    rows = res.get("tracked") or []
    if years:
        rows = [r for r in rows if int(r["date"][:4]) in years]
    if not rows:
        print("Aucune donnée de suivi.")
        return
    df = pd.DataFrame(rows)
    cols = [c for c in ["date", "ticker", "rang", "sur", "percentile", "score", "score_retournement", "profils", "rang_dans_profil", "selectionne",
                        "quality", "valuation", "growth", "potential", "risk", "drawdown", "revenue_growth_1y",
                        "diagnostic", "raison"] if c in df]
    print(df[cols].to_string(index=False))


def cmd_backtest(a, cfg):
    from scanner.backtest import run_backtest
    from scanner.collect.http import HttpClient
    ctx = _ctx(cfg)
    params = {k: v for k, v in {"start_year": a.start, "end_year": a.end, "top_n": a.top,
                                 "min_market_cap": a.min_cap, "selection": a.selection,
                                 "rebalance": "monthly" if a.monthly else ("semiannual" if a.semiannual else None)}.items()
              if v is not None}
    if a.track:
        params["track_tickers"] = a.track
    http = HttpClient(cfg["general"]["sec_user_agent"], cfg["collect"]["sec_requests_per_second"])
    res = run_backtest(ctx, params, progress=lambda d, t, m: print(f"  [{d}/{t}] {m}"), http=http)
    print(f"\nBacktest #{res['id']}")
    for k, s in res["summary"].items():
        print(f"  {k:12s} CAGR {s['cagr'] * 100:6.1f} %  | drawdown max {(s['max_drawdown'] or 0) * 100:5.1f} %"
              f"  | total {s['total_return'] * 100:7.0f} %")
    print("  Statistiques :", {k: (round(v, 3) if isinstance(v, float) else v) for k, v in res["hit_stats"].items()})
    if res["coverage"]:
        print("  Couverture de l'univers historique :",
              ", ".join(f"{c['year']}: {c['ratio'] * 100:.0f} %" for c in res["coverage"]))
    print("\nRang des sociétés suivies :")
    _print_track(res)


def cmd_rank(a, cfg):
    """Rang d'une société aux dates de sélection demandées (backtest ciblé)."""
    from scanner.backtest import run_backtest
    ctx = _ctx(cfg)
    years = [int(y) for y in a.years]
    res = run_backtest(ctx, {"start_year": min(years), "end_year": max(years), "track_tickers": [a.ticker.upper()],
                             "track_years": years, "measure_coverage": False,
                             "rebalance": "semiannual" if a.semiannual else "annual"},
                       progress=lambda d, t, m: print(f"  [{d}/{t}] {m}"))
    _print_track(res, set(years))
    for r in res["tracked"]:
        if int(r["date"][:4]) in years and r.get("explication"):
            print(f"\n{r['ticker']} au {r['date']} — rang {r['rang']}/{r['sur']} — {r.get('diagnostic')}")
            for e in r.get("pourquoi_profils") or []:
                print("    PROFIL :", e)
            for e in r["explication"]:
                print("   ", e)


def cmd_study(a, cfg):
    import pandas as pd
    from scanner.historical import study
    st = study(_ctx(cfg))
    df = pd.DataFrame(st["rows"])
    if df.empty:
        print("Pas de données (lancez d'abord `full`).")
        return
    pd.set_option("display.width", 220)
    print(df[["groupe", "ticker", "date", "market_cap", "gross_margin", "rnd_intensity", "revenue_cagr_3y", "ps",
              "implied_growth", "growth_gap", "theme_tailwind", "rendement_3ans", "rendement_5ans"]].round(3).to_string(index=False))
    print("\nProfil médian :")
    print(pd.DataFrame(st["profile"]).round(3).to_string())


def cmd_simulate(a, cfg):
    """Chaque année X € répartis sur les N premiers du scanner, conservés jusqu'à aujourd'hui."""
    import pandas as pd
    from scanner.backtest import list_backtests
    from scanner.simulation import simulate
    ctx = _ctx(cfg)
    bid = a.backtest or int(list_backtests(ctx).iloc[0]["id"])
    s = simulate(ctx, bid, a.amount, a.top, a.start, a.end, a.currency)
    S = s["summary"]
    pd.set_option("display.width", 220)
    print(f"\n{a.amount:.0f} {a.currency}/an sur les {a.top} premiers, {s['params']['debut']}-{s['params']['fin']}, "
          f"valorisé au {s['params']['date_valorisation']} (backtest #{bid})")
    print(f"  Scanner      : investi {S['investi']:,.0f} -> {S['valeur']:,.0f} (x{S['multiple']:.2f}, {S['taux_annuel'] * 100:.1f} %/an)")
    for n, b in s["benchmarks"].items():
        print(f"  {n:12s} : investi {b['investi']:,.0f} -> {b['valeur']:,.0f} (x{b['multiple']:.2f}, {(b['taux_annuel'] or 0) * 100:.1f} %/an)")
    print(f"  Lignes : {S['lignes']} | en hausse {S['en_hausse']} | en baisse {S['en_baisse']} | x2+ {S['x2_ou_plus']} | "
          f"x5+ {S['x5_ou_plus']} | x10+ {S['x10_ou_plus']} | -50 % ou pire {S['perte_50_ou_plus']}")
    print("\nPar année d'achat :")
    print(s["per_year"].round(2).to_string(index=False))
    print("\nDétail (meilleure → pire) :")
    for y, g in s["lines"].groupby("annee"):
        g = g.sort_values("multiple", ascending=False)
        print(f"  {y} : " + " | ".join(f"{r.ticker} x{r.multiple:.2f}" for r in g.itertuples()))
    if a.csv:
        s["lines"].to_csv(a.csv, index=False)
        print(f"\nDétail exporté : {a.csv}")


def _strategy_rules(cfg):
    st = cfg["strategy"]
    return {"min_market_cap": st["min_market_cap"], "trend": st["trend"], "max_per_sector": st["max_per_sector"],
            "top_n": st["top_n"], "rank": st.get("rank", "score"), "filter": st.get("filter", "aucun")}


def cmd_strategy(a, cfg):
    """Valide la stratégie satellites (réglage 2012-2018, vérification 2019-aujourd'hui) et enregistre les règles."""
    import pickle
    from scanner import strategy as S
    from scanner.config import save_local_overrides
    ctx = _ctx(cfg)
    st = cfg["strategy"]
    res = S.validate(ctx, a.amount or st["amount"], a.top or st["top_n"], st["min_market_cap"], st["currency"],
                     progress=lambda i, n, m: print(f"  [{i}/{n}] {m}", flush=True))
    pickle.dump(res, open(resolve_path("data/strategy_validation.pkl"), "wb"))
    print_strategy_report(res, a.amount or st["amount"])
    ch = res["regles_choisies"]
    local = resolve_path("config/config.local.yaml")
    import yaml
    ov = yaml.safe_load(open(local)) if local.exists() else {}
    ov = ov or {}
    ov.setdefault("strategy", {}).update({"trend": ch["tendance"],
                                          "max_per_sector": 0 if ch["max_par_secteur"] == "illimité" else ch["max_par_secteur"]})
    save_local_overrides(ov)
    print("\nRègles retenues enregistrées dans config/config.local.yaml")


def print_strategy_report(res, amount):
    def line(label, inv, val, tri):
        return f"  {label:28s} investi {inv:>9,.0f} -> {val:>10,.0f}  ({(tri or 0) * 100:5.1f} %/an)"
    ch = res["regles_choisies"]
    print(f"\nRègles choisies sur 2012-2018 : tendance = {ch['tendance']}, max par secteur = {ch['max_par_secteur']}, "
          f"top {ch['top_n']}, capitalisation >= {ch['min_market_cap'] / 1e9:.0f} Md$")
    print("\nToutes les variantes (rendement annuel apprentissage | vérification) :")
    for v in res["variantes"]:
        print(f"  tendance {v['tendance']:12s} max/secteur {str(v['max_par_secteur']):8s} "
              f"{(v['tri_apprentissage'] or 0) * 100:6.1f} % | {(v['tri_verification'] or 0) * 100:6.1f} %")
    ver = res["verification"]
    n = len(ver["dates"])
    print(f"\nVÉRIFICATION 2019-aujourd'hui (règles figées, {n} versements de {amount:.0f}) :")
    r = ver["resultat"]
    print(line("Stratégie", r["investi"], r["valeur"], r["tri"]))
    for k, b in ver["indices"].items():
        print(line(k, r["investi"], b["valeur"], b["tri"]))
    for key, lab, idx in (("complet_avril", "COMPLET avril 2012-aujourd'hui", "indices_avril"),
                          ("complet_octobre", "COMPLET octobre (autre mois)", "indices_octobre")):
        r = res[key]
        print(f"\n{lab} :")
        print(line("Stratégie", r["investi"], r["valeur"], r["tri"]))
        for k, b in res[idx].items():
            print(line(k, r["investi"], b["valeur"], b["tri"]))
    r = res["sans_meilleur_gagnant"]
    print(f"\nSans le meilleur gagnant ({res['meilleur_gagnant']}, remplacé par la société suivante) :")
    print(line("Stratégie", r["investi"], r["valeur"], r["tri"]))
    r = res["sans_regle_de_vente"]
    print("Sans la règle de vente :")
    print(line("Stratégie", r["investi"], r["valeur"], r["tri"]))
    ventes = res["complet_avril"]["ventes"]
    if len(ventes):
        print(f"\nVentes déclenchées (déclin structurel) : {len(ventes)}")
        for v in ventes.itertuples():
            print(f"  {v.date_vente} : {v.ticker} (acheté {v.date_achat}) {v.investi:,.0f} -> {v.produit:,.0f} — {v.raison}")
    ach = res["complet_avril"]["achats"]
    print("\nAchats par année :")
    for d, g in ach.groupby("date"):
        print(f"  {d[:4]} : " + ", ".join(g["ticker"]))


def cmd_satellites(a, cfg):
    """Sélection du jour selon les règles validées."""
    from scanner import strategy as S
    ctx = _ctx(cfg)
    st = cfg["strategy"]
    df = S.todays_selection(ctx, _strategy_rules(cfg), exclude_indices=st.get("exclude_nasdaq100_today", True))
    if df.empty:
        print("Aucune sélection (lancez d'abord `python run_scan.py full`).")
        return
    amt = a.amount or st["amount"]
    df["montant"] = amt / len(df)
    df["market_cap"] = (df["market_cap"] / 1e9).round(0)
    df["drawdown"] = (df["drawdown"] * 100).round(0)
    print(f"\nSélection satellites ({len(df)} sociétés, {amt:.0f} {st['currency']} à parts égales) — "
          f"règles : classement {st.get('rank', 'score')}, filtre {st.get('filter', 'aucun')}, tendance {st['trend']}, "
          f"max {st['max_per_sector']} par secteur, >= {st['min_market_cap'] / 1e9:.0f} Md$, "
          + ("hors Nasdaq-100" if st.get("exclude_nasdaq100_today", True) else "Nasdaq-100 inclus"))
    print(df[["ticker", "name", "sector", "score", "profiles", "market_cap", "drawdown", "risk_level", "montant"]]
          .to_string(index=False))


def cmd_grid(a, cfg):
    """Teste des milliers de configurations et résume ce qui marche vraiment."""
    import pandas as pd
    from scanner import gridsearch as G
    if a.report_only:
        df = pd.read_csv(resolve_path("data/grid_results.csv"))
    else:
        df = G.run(workers=a.workers, progress=lambda i, n, m: print(f"  [{i}/{n}] {m}", flush=True))
    print_grid_report(df)


def print_grid_report(df):
    import json
    import pandas as pd
    pd.set_option("display.width", 220)
    bench = json.load(open(resolve_path("data/grid_benchmarks.json")))
    pct = lambda v: "n.d." if v is None or pd.isna(v) else f"{v * 100:.1f} %"  # noqa: E731
    print(f"\n{len(df)} configurations testées.")
    print("Référence Nasdaq-100 (rendement annuel, mêmes versements) : "
          + ", ".join(f"{k} {pct(bench['Nasdaq-100|' + k])}" for k in ("apprentissage", "verification", "complet_avril",
                                                                         "complet_octobre")))
    for k, lab in (("apprentissage", "2012-2018"), ("verification", "2019-2026"), ("complet_avril", "complet avril"),
                   ("complet_octobre", "complet octobre")):
        print(f"  battent le Nasdaq sur {lab:16s}: {(df[f'ecart_{k}'] > 0).mean() * 100:5.1f} % des configurations")
    print(f"  battent le Nasdaq sur LES 3 tests (robustes) : {(df['robustesse'] > 0).mean() * 100:.1f} %")
    print("\nEffet de chaque paramètre (rendement annuel médian : complet avril | vérification 2019-2026 | % robustes) :")
    labels = {"min_cap": "capitalisation min", "top": "nombre de sociétés", "rank": "critère de classement",
              "filter": "filtre", "trend": "tendance", "max_sec": "max par secteur", "excl": "exclusions",
              "hold": "détention"}
    main = df[(df["max_sec"] == 0) & (df["excl"] == "aucun") & (df["hold"] == "toujours")]
    for col, lab in labels.items():
        base = main if col not in ("max_sec", "excl", "hold") else df
        g = base.groupby(col).agg(av=("tri_complet_avril", "median"), ve=("tri_verification", "median"),
                                  rob=("robustesse", lambda s: (s > 0).mean()), n=("robustesse", "size"))
        print(f"  {lab} :")
        for idx, r in g.iterrows():
            name = f"{idx / 1e9:.0f} Md$" if col == "min_cap" else idx
            print(f"     {str(name):14s} {pct(r.av):>8s} | {pct(r.ve):>8s} | {r.rob * 100:5.1f} %  (n={r.n})")
    best_learn = df.sort_values("tri_apprentissage", ascending=False).iloc[0]
    print("\nCHOIX HONNÊTE : meilleure configuration sur 2012-2018 uniquement, puis vérifiée sur 2019-2026 :")
    print(f"  {_cfg_label(best_learn)} -> apprentissage {pct(best_learn.tri_apprentissage)}, "
          f"vérification {pct(best_learn.tri_verification)} (Nasdaq {pct(bench['Nasdaq-100|verification'])})")
    print("\nLes 15 configurations les plus ROBUSTES (le moins bon de leurs 3 tests vs Nasdaq) :")
    for r in df.sort_values("robustesse", ascending=False).head(15).itertuples():
        print(f"  {_cfg_label(r)}\n      2012-18 {pct(r.tri_apprentissage)} | 2019-26 {pct(r.tri_verification)} | "
              f"avril {pct(r.tri_complet_avril)} | octobre {pct(r.tri_complet_octobre)} | sans {r.meilleure_ligne} "
              f"{pct(getattr(r, 'tri_sans_meilleure_ligne', None))}")


def _cfg_label(r):
    g = r if isinstance(r, dict) else (r._asdict() if hasattr(r, "_asdict") else r.to_dict())
    return (f"≥{g['min_cap'] / 1e9:.0f} Md$, top {g['top']}, classement {g['rank']}, filtre {g['filter']}, "
            f"tendance {g['trend']}, max/secteur {g['max_sec'] or '-'}, exclusion {g['excl']}, détention {g['hold']}")


def cmd_schedule(a, cfg):
    from scanner.pipeline import run_full
    while True:
        try:
            run_full(cfg)
        except Exception as exc:  # noqa: BLE001
            print("Échec :", exc)
        print(f"Prochaine analyse dans {a.every} h")
        time.sleep(a.every * 3600)


def cmd_watch(a, cfg):
    from scanner import watchlist as wl
    ctx = _ctx(cfg)
    if a.action == "add":
        det = ctx.store.score_details(a.ticker.upper()) or {}
        ft = det.get("features", {})
        wl.add(ctx.store, a.ticker, a.note or "", a.target, a.conviction or 3, det.get("score", {}).get("global"),
               ft.get("price"))
    elif a.action == "remove":
        wl.remove(ctx.store, a.ticker)
    elif a.action == "set":
        wl.update(ctx.store, a.ticker, **{k: v for k, v in {"note": a.note, "target_price": a.target,
                                                            "conviction": a.conviction}.items() if v is not None})
    df = wl.get_df(ctx.store)
    print(df.to_string(index=False) if not df.empty else "Watchlist vide.")


def main():
    p = argparse.ArgumentParser(description="Scanner de futurs grands gagnants boursiers")
    p.add_argument("--config", default=None)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("full")
    f.add_argument("--max", type=int)
    f.add_argument("--min-cap", type=float)
    f.add_argument("--force", action="store_true")
    f.add_argument("--enrich", type=int, default=300)
    sub.add_parser("analyze")
    t = sub.add_parser("top")
    t.add_argument("-n", type=int, default=30)
    b = sub.add_parser("backtest")
    b.add_argument("--start", type=int)
    b.add_argument("--end", type=int)
    b.add_argument("--top", type=int)
    b.add_argument("--min-cap", type=float)
    b.add_argument("--selection", help="score | opportunities | profile:F")
    b.add_argument("--track", nargs="*")
    b.add_argument("--semiannual", action="store_true")
    b.add_argument("--monthly", action="store_true", help="une sélection le 1er de chaque mois")
    r = sub.add_parser("rank")
    r.add_argument("ticker")
    r.add_argument("years", nargs="+")
    r.add_argument("--semiannual", action="store_true", help="dates de sélection en avril ET octobre")
    sub.add_parser("study")
    sg = sub.add_parser("strategy", help="valide la stratégie satellites et enregistre les règles retenues")
    sg.add_argument("--amount", type=float)
    sg.add_argument("--top", type=int)
    gr = sub.add_parser("grid", help="teste des milliers de configurations de la stratégie")
    gr.add_argument("--workers", type=int, default=4)
    gr.add_argument("--report-only", action="store_true")
    sat = sub.add_parser("satellites", help="sélection du jour selon la stratégie satellites")
    sat.add_argument("--amount", type=float)
    sm = sub.add_parser("simulate", help="X € par an sur les N premiers du scanner, conservés jusqu'à aujourd'hui")
    sm.add_argument("--amount", type=float, default=1000)
    sm.add_argument("--top", type=int, default=10)
    sm.add_argument("--start", type=int)
    sm.add_argument("--end", type=int)
    sm.add_argument("--currency", default="EUR", choices=["EUR", "USD", "GBP"])
    sm.add_argument("--backtest", type=int, help="numéro du backtest (défaut : le dernier)")
    sm.add_argument("--csv")
    s = sub.add_parser("schedule")
    s.add_argument("--every", type=float, default=24)
    w = sub.add_parser("watch")
    w.add_argument("action", choices=["add", "remove", "set", "list"])
    w.add_argument("ticker", nargs="?", default="")
    w.add_argument("--note")
    w.add_argument("--target", type=float)
    w.add_argument("--conviction", type=int, choices=[1, 2, 3, 4, 5])
    a = p.parse_args()
    cfg = load_config(a.config)
    setup_logging(resolve_path(cfg["general"]["log_path"]))
    {"full": cmd_full, "analyze": cmd_analyze, "top": cmd_top, "backtest": cmd_backtest, "rank": cmd_rank,
     "study": cmd_study, "simulate": cmd_simulate, "strategy": cmd_strategy, "grid": cmd_grid, "satellites": cmd_satellites, "schedule": cmd_schedule, "watch": cmd_watch}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
