"""Tests unitaires de la logique (données synthétiques contrôlées).

Les tests d'intégration sur données réelles sont dans test_integration.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scanner.analysis.features import compute_features, implied_growth  # noqa: E402
from scanner.analysis.fundamentals import Fundamentals  # noqa: E402
from scanner.analysis.prices import PriceSeries  # noqa: E402
from scanner.analysis.qualitative import detect_themes, diagnose_drop  # noqa: E402
from scanner.analysis.scenarios import build_scenarios, compute_base_rates, reverse_engineer  # noqa: E402
from scanner.cleaning import build_fact_arrays, clean_prices  # noqa: E402
from scanner.config import load_config  # noqa: E402
from scanner.detection import classify_profiles  # noqa: E402
from scanner.scoring import score_company  # noqa: E402
from scanner.storage import Storage  # noqa: E402
from scanner import watchlist as wl  # noqa: E402

CFG = load_config()


def annual(concept_rows, std, year, val, filed_lag=60, prio=0):
    end = f"{year}-12-31"
    start = f"{year}-01-01"
    filed = (pd.Timestamp(end) + pd.Timedelta(days=filed_lag)).date().isoformat()
    concept_rows.setdefault(std, []).append([start, end, val, "10-K", filed, "FY", "USD", prio])


def instant(rows, std, date, val, filed_lag=60, unit="USD"):
    filed = (pd.Timestamp(date) + pd.Timedelta(days=filed_lag)).date().isoformat()
    rows.setdefault(std, []).append([None, date, val, "10-K", filed, "FY", unit, 0])


def make_company(revenues: dict[int, float], op_margin=0.2, gross=0.6, rnd_pct=0.15, cash=5e9, debt=1e9,
                 shares=1e9, rnd_override: dict[int, float] | None = None, op_override: dict[int, float] | None = None):
    rows: dict = {}
    for y, r in revenues.items():
        annual(rows, "revenue", y, r)
        annual(rows, "gross_profit", y, r * gross)
        om = (op_override or {}).get(y, op_margin)
        annual(rows, "operating_income", y, r * om)
        annual(rows, "net_income", y, r * om * 0.8)
        annual(rows, "ocf", y, r * om * 1.0)
        annual(rows, "capex", y, r * 0.03)
        annual(rows, "rnd", y, (rnd_override or {}).get(y, r * rnd_pct))
        annual(rows, "dna", y, r * 0.04)
        d = f"{y}-12-31"
        instant(rows, "cash", d, cash)
        instant(rows, "lt_debt_total", d, debt)
        instant(rows, "equity", d, r * 0.8)
        instant(rows, "assets", d, r * 1.5)
        instant(rows, "current_assets", d, r * 0.8)
        instant(rows, "current_liabilities", d, r * 0.4)
        instant(rows, "shares_out", d, shares, unit="shares")
    return Fundamentals(build_fact_arrays({"facts": rows}))


def make_prices(start="2008-01-01", end="2026-06-30", f=lambda i, n: 50.0, split_on=None):
    idx = pd.bdate_range(start, end)
    n = len(idx)
    close = np.array([f(i, n) for i in range(n)], dtype=float)
    df = pd.DataFrame({"close": close, "adj_close": close, "split": 0.0, "dividend": 0.0, "volume": 1e6}, index=idx)
    if split_on:
        df.loc[pd.Timestamp(split_on[0]), "split"] = split_on[1]
    return PriceSeries(clean_prices(df))


# --------------------------------------------------------------- point-in-time
def test_no_lookahead_before_filing():
    f = make_company({2014: 1e9, 2015: 2e9})
    # Comptes 2015 déposés fin février 2016 : inconnus en janvier 2016
    v, end = f.ttm("revenue", np.datetime64("2016-01-15"))
    assert v == 1e9 and str(end) == "2014-12-31"
    v, end = f.ttm("revenue", np.datetime64("2016-04-01"))
    assert v == 2e9


def test_ttm_with_quarterly_ytd():
    rows: dict = {}
    annual(rows, "revenue", 2020, 100.0)
    annual(rows, "revenue", 2019, 80.0)
    rows["revenue"] += [["2021-01-01", "2021-06-30", 60.0, "10-Q", "2021-08-01", "Q2", "USD", 0],
                        ["2020-01-01", "2020-06-30", 45.0, "10-Q", "2020-08-01", "Q2", "USD", 0]]
    f = Fundamentals(build_fact_arrays({"facts": rows}))
    v, end = f.ttm("revenue", np.datetime64("2021-09-01"))
    assert v == pytest.approx(100 + 60 - 45) and str(end) == "2021-06-30"


def test_restatement_not_visible_before_its_filing():
    rows: dict = {}
    annual(rows, "revenue", 2018, 100.0)
    rows["revenue"].append(["2018-01-01", "2018-12-31", 90.0, "10-K", "2020-03-01", "FY", "USD", 0])  # retraité
    f = Fundamentals(build_fact_arrays({"facts": rows}))
    assert f.annual("revenue", np.datetime64("2019-06-01"))[-1][1] == 100.0
    assert f.annual("revenue", np.datetime64("2020-06-01"))[-1][1] == 90.0


def test_unadjusted_price_and_split_factor():
    px = make_prices("2020-01-01", "2021-12-31", f=lambda i, n: 10.0, split_on=("2021-06-01", 4))
    i = px.idx(np.datetime64("2020-06-01"))
    assert px.unadj[i] == pytest.approx(40.0)  # cours réellement coté avant le split 4:1
    assert px.unadj[-1] == pytest.approx(10.0)
    assert px.splits_between(np.datetime64("2020-06-01"), np.datetime64("2021-12-01")) == pytest.approx(4)


def test_implied_growth_monotonic():
    lo = implied_growth(10e9, 5e9, 0.15)
    hi = implied_growth(50e9, 5e9, 0.15)
    assert lo < hi


# --------------------------------------------------------------- scoring
def _features(f, px, as_of="2026-04-01"):
    ft = compute_features(f, px, as_of, vcfg=CFG["valuation_model"])
    ft["theme_tailwind"] = 0.9
    ft["structural_flag"] = False
    return ft


def test_drop_is_not_automatically_opportunity():
    """Deux sociétés -70 % : l'une aux fondamentaux intacts, l'autre en déclin."""
    px = make_prices(f=lambda i, n: 100.0 if i < n - 300 else 30.0)
    good = make_company({y: 1e9 * 1.15 ** (y - 2015) for y in range(2015, 2026)})
    bad = make_company({y: 1e10 * 0.8 ** (y - 2015) for y in range(2015, 2026)}, op_margin=-0.15, gross=0.25,
                       cash=2e8, debt=6e9)
    sg = score_company(_features(good, px), CFG)
    sb = score_company(_features(bad, px), CFG)
    assert sg["global"] > sb["global"] + 15
    assert sb["subscores"]["discount"] < sg["subscores"]["discount"]


def test_structural_flag_cancels_discount():
    px = make_prices(f=lambda i, n: 100.0 if i < n - 300 else 30.0)
    good = make_company({y: 1e9 * 1.15 ** (y - 2015) for y in range(2015, 2026)})
    ft = _features(good, px)
    ft["structural_flag"] = True
    sc = score_company(ft, CFG)
    assert sc["subscores"]["discount"] == 0


def test_drop_diagnosis_multiple_compression():
    ft = {"dd_ath": 0.6, "ath_date": "2021-11-01", "revenue": 2e9, "ps": 4.0, "op_margin": 0.2}
    snap = {"revenue": 1.6e9, "ps": 12.5, "op_margin": 0.19}
    d = diagnose_drop(ft, snap, CFG, "Technology", "Software")
    assert d["category"] in ("compression_valorisation", "bulle_degonflee")
    assert not d["is_structural"]


def test_drop_diagnosis_fundamental_decline():
    ft = {"dd_ath": 0.7, "ath_date": "2021-11-01", "revenue": 1e9, "ps": 1.0, "op_margin": -0.1}
    snap = {"revenue": 2e9, "ps": 1.6, "op_margin": 0.1}
    d = diagnose_drop(ft, snap, CFG, "Communication Services", "Internet Content")
    assert d["category"] == "degradation_fondamentale" and d["is_structural"]


# --------------------------------------------------------------- profil F
def test_profile_retournement():
    revs = {2016: 6e9, 2017: 5.5e9, 2018: 5.0e9, 2019: 4.4e9, 2020: 4.0e9, 2021: 4.0e9, 2022: 3.8e9, 2023: 3.5e9,
            2024: 3.2e9, 2025: 3.7e9}
    om = {y: (-0.08 if y < 2025 else 0.02) for y in revs}
    rnd = {y: 0.9e9 for y in revs}  # R&D maintenue malgré la baisse
    f = make_company(revs, op_override=om, rnd_override=rnd, cash=2.5e9, debt=1.5e9)
    px = make_prices(f=lambda i, n: 5.0)
    ft = _features(f, px)
    assert ft["revenue_growth_1y"] > 0.1 and ft["revenue_cagr_prev_3y"] < 0
    assert ft["revenue_down_years_prior"] >= 2
    sc = score_company(ft, CFG)
    codes = [p["code"] for p in classify_profiles(ft, sc, {"is_structural": False}, CFG)]
    assert "F" in codes
    # R&D coupée de 40 % : plus de profil F
    f2 = make_company(revs, op_override=om, rnd_override={**rnd, 2025: 0.5e9}, cash=2.5e9, debt=1.5e9)
    ft2 = _features(f2, px)
    codes2 = [p["code"] for p in classify_profiles(ft2, score_company(ft2, CFG), {"is_structural": False}, CFG)]
    assert "F" not in codes2


# --------------------------------------------------------------- scénarios
def test_scenarios_ordering_and_realism():
    ft = {"revenue": 5e9, "market_cap": 20e9, "revenue_cagr_3y": 0.15, "gross_margin": 0.6, "net_margin": 0.15,
          "op_margin": 0.2, "shares_cagr_3y": 0.0}
    sc = build_scenarios(ft, 0.9, CFG)
    m = {k: sc["scenarios"][k]["horizons"][10]["multiple"] for k in sc["scenarios"]}
    assert m["pessimiste"] < m["central"] < m["optimiste"]
    rows = reverse_engineer(ft, sc, CFG, None, 4e12)
    x10_5 = [r for r in rows if r["objectif"] == "x10" and r["horizon"] == 5 and r["jeu"] == "hypothèses centrales"][0]
    assert x10_5["croissance_ca_requise"] > 0.4
    assert "rréaliste" in x10_5["verdict"] or "improbable" in x10_5["verdict"].lower()


def test_base_rates():
    series = [[(y, 100 * 1.05 ** (y - 2010)) for y in range(2010, 2026)] for _ in range(40)]
    br = compute_base_rates(series)
    assert "5" in br and br["5"]


def test_themes():
    th = detect_themes("The company designs GPUs for accelerated computing and data center artificial intelligence.",
                       "Semiconductors", "Technology", CFG["themes"])
    assert th["tailwind"] >= 0.9 and "ia_calcul_accelere" in th["themes"]


# --------------------------------------------------------------- watchlist
def test_conviction_personal_score(tmp_path):
    s = Storage(tmp_path / "t.db")
    wl.add(s, "abc", "note", None, 5, 60, 10)
    assert wl.convictions(s)["ABC"] == 5
    assert wl.personal_score(60, 5, CFG) == 60 + 2 * CFG["scoring"]["conviction_points_per_level"]
    assert wl.personal_score(60, 1, CFG) == 60 - 2 * CFG["scoring"]["conviction_points_per_level"]
    assert wl.personal_score(98, 5, CFG) == 100
    wl.update(s, "ABC", conviction=9)
    assert wl.convictions(s)["ABC"] == 5  # borné


def test_storage_roundtrip(tmp_path):
    s = Storage(tmp_path / "t.db")
    idx = pd.bdate_range("2020-01-01", periods=10)
    df = pd.DataFrame({"close": np.arange(1, 11.0), "adj_close": np.arange(1, 11.0), "split": 0.0, "dividend": 0.0,
                       "volume": 1.0}, index=idx)
    s.save_prices("X", df)
    back = s.load_prices("X")
    assert back["close"].tolist() == df["close"].tolist() and back.index[0] == idx[0]
    s.save_fundamentals("K", {"facts": {"revenue": [[1]]}}, "USD")
    assert s.load_fundamentals("K")["facts"]["revenue"] == [[1]]


def test_email_alert_with_fake_smtp():
    from scanner.alerts import send_email
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent["host"] = host

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            sent["tls"] = True

        def login(self, u, p):
            sent["login"] = u

        def send_message(self, msg):
            sent["subject"] = msg["Subject"]

    send_email({"smtp_host": "smtp.test", "smtp_port": 587, "to": "a@b.c", "username": ""}, "Sujet", "Corps",
               smtp_cls=FakeSMTP)
    assert sent["subject"] == "Sujet" and sent["tls"]


def test_delisting_rule():
    from scanner.backtest import holding_return
    px = make_prices("2015-01-01", "2016-06-30", f=lambda i, n: 20.0 if i < n - 60 else 0.5)
    r, status = holding_return(px, np.datetime64("2015-06-01"), np.datetime64("2017-06-01"))
    assert status == "delisted_loss" and r == -1.0
    px2 = make_prices("2015-01-01", "2016-06-30", f=lambda i, n: 20.0)
    r2, status2 = holding_return(px2, np.datetime64("2015-06-01"), np.datetime64("2017-06-01"))
    assert status2 == "delisted_exit" and r2 == pytest.approx(0)


def test_scoring_robust_to_text_values():
    ft = {"forward_pe": "Infinity", "pe": "12.5", "gross_margin": float("nan"), "revenue_growth_1y": 0.1}
    sc = score_company(ft, CFG)
    assert 0 <= sc["global"] <= 100


def test_themes_with_missing_summary():
    assert detect_themes(float("nan"), "Semiconductors", None, CFG["themes"])["tailwind"] > 0


def test_money_weighted_rate():
    from scanner.simulation import money_weighted_rate
    lines = pd.DataFrame([{"date_achat": "2020-11-28", "investi": 1000.0, "valeur_aujourdhui": 2000.0}])
    r = money_weighted_rate(lines, np.datetime64("2026-11-28"))
    assert r == pytest.approx(2 ** (1 / 6) - 1, abs=0.002)


def test_recent_price_gap_is_not_delisting():
    from datetime import date as _d
    from scanner.backtest import holding_return
    end = pd.Timestamp(_d.today()) - pd.Timedelta(days=9)
    px = make_prices((end - pd.Timedelta(days=200)).date().isoformat(), end.date().isoformat(),
                     f=lambda i, n: 100.0 if i < n - 60 else 40.0)
    r, status = holding_return(px, np.datetime64((end - pd.Timedelta(days=150)).date().isoformat()),
                               np.datetime64(_d.today().isoformat()))
    assert status == "last_price" and r == pytest.approx(-0.6)


def test_strategy_select_rules():
    from scanner.strategy import select
    rows = [{"ticker": f"T{i}", "score": 90 - i, "market_cap": 2e10, "sector": "Technology" if i < 5 else f"S{i}",
             "structural": i == 6, "sma200_ratio": 0.7 if i == 7 else 1.1, "ret_6m": -0.3 if i == 7 else 0.1,
             "mom_12_1": 0.1, "profiles": ""} for i in range(12)]
    rows.append({"ticker": "SMALL", "score": 99, "market_cap": 1e9, "sector": "X", "structural": False,
                 "sma200_ratio": 1.2, "ret_6m": 0.2, "mom_12_1": 0.2, "profiles": ""})
    picks = select(rows, {"min_market_cap": 1e10, "trend": "no_freefall", "max_per_sector": 2, "top_n": 5})
    assert picks[:2] == ["T0", "T1"] and "T2" not in picks       # max 2 par secteur
    assert "T6" not in picks and "T7" not in picks and "SMALL" not in picks  # déclin structurel, chute libre, trop petite


def test_guide_verdicts():
    from scanner.guide import analyze
    good = {"features": {"ticker": "AAA", "dd_ath": 0.5, "revenue_cagr_3y": 0.2, "revenue_growth_1y": 0.2,
                         "op_margin_change_3y": 0.05, "fcf": 1e9, "shares_cagr_3y": 0.0, "net_debt_ebitda": -1},
            "score": {"global": 80, "risk_level": "Faible", "data_coverage": 0.9},
            "diagnosis": {"category": "compression_valorisation", "revenue_change_since_ath": 0.3},
            "reverse_engineering": [{"objectif": "x3", "horizon": 10, "jeu": "hypothèses centrales", "verdict": "Plausible",
                                     "croissance_ca_requise": 0.1}],
            "scenarios": {"scenarios": {"central": {"horizons": {"10": {"multiple": 3.0}}}}}}
    assert analyze(good)["verdict"] == "✅"
    bad = dict(good, diagnosis={"category": "degradation_fondamentale", "label": "Dégradation fondamentale"})
    assert analyze(bad)["verdict"] == "❌"
    asia = dict(good, features=dict(good["features"], ticker="000660.KS"), score={**good["score"], "global": 65})
    assert analyze(asia)["verdict"] == "⚠️"


def test_cfd_position_size():
    from scanner.trading import position_size
    s = position_size(100, 5, 5000, 4900, 5200, fx_instr_to_compte=1.0, levier_max=20)
    assert s.quantite == pytest.approx(0.05) and s.perte_si_stop == 5
    assert s.gain_si_objectif == pytest.approx(10) and s.ratio == pytest.approx(2)
    assert s.exposition == pytest.approx(250) and s.marge == pytest.approx(12.5)


def test_elliott_rules():
    from scanner.trading import elliott_impulse
    mk = lambda xs, start: [{"type": t, "prix": x} for t, x in zip((start * 3)[:6], xs)]
    ok = elliott_impulse(mk([100, 120, 110, 150, 135, 160], "BH"))
    assert ok and ok["sens"] == "haussière"
    assert elliott_impulse(mk([100, 120, 95, 150, 135, 160], "BH")) is None   # vague 2 sous le départ
    assert elliott_impulse(mk([100, 120, 110, 150, 118, 160], "BH")) is None  # vague 4 chevauche la vague 1
