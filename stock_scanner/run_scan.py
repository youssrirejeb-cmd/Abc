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
     "study": cmd_study, "simulate": cmd_simulate, "schedule": cmd_schedule, "watch": cmd_watch}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
