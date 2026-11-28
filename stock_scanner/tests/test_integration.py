"""Tests d'intégration sur les VRAIES données de la base locale (ignorés si
la base n'a pas encore été remplie par `python run_scan.py full`)."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scanner.config import load_config, resolve_path  # noqa: E402

CFG = load_config()
DB = resolve_path(CFG["general"]["db_path"])
pytestmark = pytest.mark.skipif(not DB.exists(), reason="base locale absente")


@pytest.fixture(scope="module")
def ctx():
    from scanner.pipeline import make_context
    return make_context(CFG)


def _company(ctx, t):
    c = ctx.store.company(t)
    if not c or ctx.store.load_prices(t) is None:
        pytest.skip(f"{t} absent de la base")
    return c


def test_nvidia_2015_point_in_time(ctx):
    """Nvidia mi-2015 : ~10 Md$ de capitalisation, CA ~4,7 Md$, P/S ~2-3, trésorerie nette."""
    from scanner.pipeline import analyze_company
    c = _company(ctx, "NVDA")
    a = analyze_company(ctx, c | {"summary": None}, np.datetime64("2015-06-30"))
    ft = a["features"]
    assert 8e9 < ft["market_cap"] < 14e9
    assert 4.3e9 < ft["revenue"] < 5.2e9
    assert 1.5 < ft["ps"] < 3.5
    assert ft["net_debt"] < 0
    assert ft["gross_margin"] > 0.5
    assert ft["implied_growth"] < ft["expected_growth_10y"] + 0.02  # le marché anticipait peu


def test_latest_run_has_scores(ctx):
    df = ctx.store.scores_df()
    if df.empty:
        pytest.skip("aucun run")
    assert df["global_score"].between(0, 100).all()
    assert df["risk"].dropna().between(0, 100).all()
    det = ctx.store.score_details(df.iloc[0]["ticker"])
    assert "explanation" in det["score"] and "scenarios" in det
