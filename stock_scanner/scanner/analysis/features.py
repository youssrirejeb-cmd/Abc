"""Module 3 & 4 : analyse financière et analyse de valorisation (point-in-time).

`compute_features` calcule, pour une société et une date, l'ensemble des
indicateurs financiers et de valorisation à partir des seules données
disponibles à cette date.
"""
from __future__ import annotations

import math

import numpy as np

from .fundamentals import Fundamentals
from .prices import PriceSeries

Y = np.timedelta64(365, "D")


def _safe_div(a, b):
    if a is None or b is None:
        return None
    try:
        if b == 0 or not math.isfinite(a) or not math.isfinite(b):
            return None
    except TypeError:
        return None
    return a / b


def _cagr(v_now, v_then, years):
    if v_now is None or v_then is None or v_then <= 0 or v_now <= 0 or years <= 0:
        return None
    return (v_now / v_then) ** (1 / years) - 1


def _clip(x, lo, hi):
    return None if x is None else max(lo, min(hi, x))


def implied_growth(ev: float | None, revenue: float | None, fcf_margin_norm: float | None,
                   r: float = 0.09, multiple: float = 18, years: int = 10) -> float | None:
    """Croissance annuelle du CA « implicite » dans la valorisation actuelle.

    On cherche g tel que : EV x (1+r)^N = CA x (1+g)^N x marge_FCF x multiple
    (l'investisseur obtient son rendement exigé r si la société délivre g).
    """
    if not ev or not revenue or revenue <= 0 or not fcf_margin_norm or fcf_margin_norm <= 0 or ev <= 0:
        return None
    x = ev * (1 + r) ** years / (revenue * fcf_margin_norm * multiple)
    return _clip(x ** (1 / years) - 1, -0.30, 1.0)


def normalized_fcf_margin(fcf_m, op_m, gross_m):
    cands = [x for x in (fcf_m, (op_m or 0) * 0.8 if op_m is not None else None,
                         (gross_m or 0) * 0.25 if gross_m is not None else None) if x is not None]
    if not cands:
        return None
    return _clip(max(cands), 0.03, 0.40)


def market_cap_at(f: Fundamentals, px: PriceSeries, date, adr_factor: float = 1.0) -> float | None:
    i = px.idx(date)
    if i < 0:
        return None
    sh = f.shares(date)
    if not sh:
        return None
    return float(px.unadj[i] * sh * adr_factor)


def compute_features(f: Fundamentals, px: PriceSeries | None, as_of, adr_factor: float = 1.0,
                     live: dict | None = None, vcfg: dict | None = None, with_history: bool = True) -> dict:
    """Calcule les indicateurs. `live` = métadonnées Yahoo (uniquement en direct)."""
    vcfg = vcfg or {}
    as_of = np.datetime64(str(as_of)[:10], "D")
    ft: dict = {"as_of": str(as_of)}

    # ------------------------------------------------------------- cours
    if px is not None and len(px):
        ft.update(px.features(as_of))
    if ft.get("stale_price"):
        return ft

    # --------------------------------------------------------- compte de résultat
    rev, rev_end = f.ttm("revenue", as_of)
    ft["revenue"] = rev
    ft["period_end"] = str(rev_end) if rev_end is not None else None
    rev_hist = {k: f.ttm("revenue", as_of - k * Y)[0] for k in (1, 2, 3, 4, 5, 10)}
    def _growth(a, b):
        r_ = _safe_div(a, b)
        return (r_ - 1) if (r_ is not None and b and b > 0 and a is not None and a > 0) else None

    ft["revenue_growth_1y"] = _growth(rev, rev_hist[1])
    ft["revenue_growth_prev_1y"] = _growth(rev_hist[1], rev_hist[2])
    ft["revenue_cagr_3y"] = _cagr(rev, rev_hist[3], 3)
    ft["revenue_cagr_5y"] = _cagr(rev, rev_hist[5], 5)
    ft["revenue_cagr_10y"] = _cagr(rev, rev_hist[10], 10)
    prev3 = _cagr(rev_hist[1], rev_hist[4], 3)
    ft["revenue_cagr_prev_3y"] = prev3
    # années de baisse du CA (sur les 4 ans précédant la dernière année)
    pairs = [(rev_hist[k], rev_hist[k + 1]) for k in (1, 2, 3, 4)]
    known = [(a, b) for a, b in pairs if a and b]
    ft["revenue_down_years_prior"] = sum(1 for a, b in known if a < b) if known else None
    if ft["revenue_growth_1y"] is not None and prev3 is not None:
        ft["revenue_acceleration"] = ft["revenue_growth_1y"] - prev3
    chain = [rev] + [rev_hist[k] for k in (1, 2, 3, 4, 5)]
    yoy = [(_safe_div(chain[i], chain[i + 1]) or 0) - 1 for i in range(5) if chain[i] and chain[i + 1]]
    ft["revenue_consistency"] = (sum(1 for g in yoy if g > 0) / len(yoy)) if yoy else None

    gp = f.gross_profit(as_of)
    op, _ = f.ttm("operating_income", as_of)
    ni, _ = f.ttm("net_income", as_of)
    rnd, _ = f.ttm("rnd", as_of)
    sbc, _ = f.ttm("sbc", as_of)
    fcf = f.fcf(as_of)
    ebitda = f.ebitda(as_of)
    ft.update({"gross_profit": gp, "operating_income": op, "net_income": ni, "fcf": fcf, "ebitda": ebitda,
               "rnd": rnd})
    ft["gross_margin"] = _clip(_safe_div(gp, rev), -1, 1) if rev and rev > 0 else None
    ft["op_margin"] = _clip(_safe_div(op, rev), -5, 1) if rev and rev > 0 else None
    ft["net_margin"] = _clip(_safe_div(ni, rev), -5, 1) if rev and rev > 0 else None
    ft["fcf_margin"] = _clip(_safe_div(fcf, rev), -5, 1) if rev and rev > 0 else None
    rnd_prev, _ = f.ttm("rnd", as_of - Y)
    rnd_prev3, _ = f.ttm("rnd", as_of - 3 * Y)
    ft["rnd_change_1y"] = (rnd / rnd_prev - 1) if (rnd and rnd_prev and rnd_prev > 0) else None
    ft["rnd_change_3y"] = (rnd / rnd_prev3 - 1) if (rnd and rnd_prev3 and rnd_prev3 > 0) else None
    ft["rnd_intensity"] = _clip(_safe_div(rnd, rev), 0, 3) if rev and rev > 0 and rnd is not None else None
    ft["sbc_intensity"] = _clip(_safe_div(sbc, rev), 0, 3) if rev and rev > 0 and sbc is not None else None

    def margin_at(concept_fn, t):
        r_, _ = f.ttm("revenue", t)
        v = concept_fn(t)
        return _clip(_safe_div(v, r_), -5, 1) if r_ and r_ > 0 and v is not None else None

    gm_fn = f.gross_profit
    op_fn = lambda t: f.ttm("operating_income", t)[0]  # noqa: E731
    ft["gross_margin_3y_ago"] = margin_at(gm_fn, as_of - 3 * Y)
    ft["op_margin_1y_ago"] = margin_at(op_fn, as_of - Y)
    ft["op_margin_3y_ago"] = margin_at(op_fn, as_of - 3 * Y)
    if ft["gross_margin"] is not None and ft["gross_margin_3y_ago"] is not None:
        ft["gross_margin_change_3y"] = ft["gross_margin"] - ft["gross_margin_3y_ago"]
    if ft["op_margin"] is not None and ft["op_margin_3y_ago"] is not None:
        ft["op_margin_change_3y"] = ft["op_margin"] - ft["op_margin_3y_ago"]
    if ft["op_margin"] is not None and ft["op_margin_1y_ago"] is not None:
        ft["op_margin_change_1y"] = ft["op_margin"] - ft["op_margin_1y_ago"]
    gms = [margin_at(gm_fn, as_of - k * Y) for k in range(5)]
    gms = [g for g in gms if g is not None]
    ft["gross_margin_std_5y"] = float(np.std(gms)) if len(gms) >= 3 else None

    # ------------------------------------------------------------- bilan
    cash = f.cash_total(as_of)
    debt = f.total_debt(as_of)
    equity, _ = f.instant("equity", as_of)
    assets, _ = f.instant("assets", as_of)
    ca, _ = f.instant("current_assets", as_of)
    cl, _ = f.instant("current_liabilities", as_of)
    gw, _ = f.instant("goodwill", as_of)
    interest, _ = f.ttm("interest_expense", as_of)
    ft.update({"cash": cash, "debt": debt, "equity": equity, "assets": assets})
    ft["net_debt"] = (debt - cash) if (debt is not None and cash is not None) else None
    if ft["net_debt"] is not None and ebitda is not None:
        if ft["net_debt"] <= 0:
            ft["net_debt_ebitda"] = -1.0          # trésorerie nette
        elif ebitda > 0:
            ft["net_debt_ebitda"] = ft["net_debt"] / ebitda
        else:
            ft["net_debt_ebitda"] = 99.0          # dette sans EBITDA positif
    if op is not None:
        if interest and interest > 0:
            ft["interest_coverage"] = op / interest
        elif debt is not None and debt < (assets or 1) * 0.02:
            ft["interest_coverage"] = 50.0
    ft["current_ratio"] = _safe_div(ca, cl)
    ft["goodwill_to_assets"] = _safe_div(gw, assets)
    ft["equity_ratio"] = _safe_div(equity, assets)
    if fcf is not None and fcf < 0 and cash is not None:
        ft["cash_runway_years"] = cash / -fcf
    # ROIC
    if op is not None and equity is not None:
        tax, _ = f.ttm("income_tax", as_of)
        pretax, _ = f.ttm("pretax_income", as_of)
        tr = _clip(_safe_div(tax, pretax), 0.0, 0.35) if (pretax and pretax > 0) else 0.21
        invested = equity + (debt or 0) - (cash or 0)
        if invested > 0:
            ft["roic"] = _clip(op * (1 - (tr if tr is not None else 0.21)) / invested, -2, 3)
        if equity > 0 and ni is not None:
            ft["roe"] = _clip(ni / equity, -3, 3)
    roics = []
    for k in range(5):
        t = as_of - k * Y
        o, _ = f.ttm("operating_income", t)
        e, _ = f.instant("equity", t)
        if o is None or e is None:
            continue
        inv = e + (f.total_debt(t) or 0) - (f.cash_total(t) or 0)
        if inv > 0:
            roics.append(o * 0.79 / inv)
    ft["roic_years_above_12"] = sum(1 for r in roics if r > 0.12) if roics else None
    ft["roic_history_n"] = len(roics)

    # --------------------------------------------------------- actions & BPA
    sh = f.shares(as_of)
    ft["shares"] = sh
    sh3 = f.shares(as_of - 3 * Y)
    if sh and sh3 and px is not None and len(px):
        sh3_adj = sh3 * px.splits_between(as_of - 3 * Y, as_of)
        ft["shares_cagr_3y"] = _cagr(sh, sh3_adj, 3)
    ni3, _ = f.ttm("net_income", as_of - 3 * Y)
    if ni and ni3 and sh and sh3 and ni > 0 and ni3 > 0 and px is not None and len(px):
        eps_now = ni / sh
        eps3 = ni3 / (sh3 * px.splits_between(as_of - 3 * Y, as_of))
        ft["eps_cagr_3y"] = _cagr(eps_now, eps3, 3)

    # --------------------------------------------------------- valorisation
    mcap = None
    if live and live.get("marketCap"):
        mcap = float(live["marketCap"])
    elif px is not None and "price" in ft and sh:
        mcap = ft["price"] * sh * adr_factor
    ft["market_cap"] = mcap
    if mcap:
        ev = mcap + (ft["net_debt"] or 0.0)
        ft["ev"] = ev
        ft["ps"] = _safe_div(mcap, rev) if rev and rev > 0 else None
        ft["ev_sales"] = _safe_div(ev, rev) if rev and rev > 0 else None
        ft["pe"] = _safe_div(mcap, ni) if ni and ni > 0 else None
        ft["ev_ebitda"] = _safe_div(ev, ebitda) if ebitda and ebitda > 0 else None
        ft["ev_fcf"] = _safe_div(ev, fcf) if fcf and fcf > 0 else None
        ft["fcf_yield"] = _safe_div(fcf, mcap)
        ft["earnings_yield"] = _safe_div(ni, mcap)
        ft["ev_gross_profit"] = _safe_div(ev, gp) if gp and gp > 0 else None
    if live:
        for k_src, k_dst in (("forwardPE", "forward_pe"), ("recommendationMean", "analyst_rating"),
                             ("numberOfAnalystOpinions", "n_analysts"), ("beta", "beta"),
                             ("shortPercentOfFloat", "short_interest"), ("heldPercentInsiders", "insider_own")):
            if live.get(k_src) is not None:
                ft[k_dst] = live[k_src]
        tp, cp = live.get("targetMeanPrice"), live.get("currentPrice")
        if tp and cp:
            ft["target_upside"] = tp / cp - 1
        if live.get("rev_growth_+1y") is not None:
            ft["analyst_rev_growth_next"] = _clip(live["rev_growth_+1y"], -0.5, 2)
        if live.get("rev_growth_0y") is not None:
            ft["analyst_rev_growth_cur"] = _clip(live["rev_growth_0y"], -0.5, 2)
        if live.get("eps_revision_90d") is not None:
            ft["eps_revision_90d"] = _clip(live["eps_revision_90d"], -1, 2)
        if live.get("eps_ltg") is not None:
            ft["eps_ltg"] = _clip(live["eps_ltg"], -0.5, 1.5)

    # historique de valorisation (P/S, P/E) : 10 ans, trimestriel
    if with_history and px is not None and len(px) and sh:
        ps_hist, pe_hist = [], []
        for q in range(1, 41):
            t = as_of - np.timedelta64(int(91.3 * q), "D")
            if px.first_date is None or t < px.first_date:
                break
            m = market_cap_at(f, px, t, adr_factor)
            r_, _ = f.ttm("revenue", t)
            if m and r_ and r_ > 0:
                ps_hist.append(m / r_)
                n_, _ = f.ttm("net_income", t)
                if n_ and n_ > 0:
                    pe_hist.append(m / n_)
        if len(ps_hist) >= 8 and ft.get("ps"):
            arr = np.array(ps_hist)
            ft["ps_hist_median"] = float(np.median(arr))
            ft["ps_hist_pct"] = float((arr < ft["ps"]).mean())
            ft["ps_vs_hist"] = ft["ps"] / ft["ps_hist_median"] if ft["ps_hist_median"] > 0 else None
        if len(pe_hist) >= 8 and ft.get("pe"):
            arr = np.array(pe_hist)
            ft["pe_hist_median"] = float(np.median(arr))
            ft["pe_hist_pct"] = float((arr < ft["pe"]).mean())

    # croissance implicite (DCF inversé) vs croissance attendue
    m_norm = normalized_fcf_margin(ft.get("fcf_margin"), ft.get("op_margin"), ft.get("gross_margin"))
    ft["fcf_margin_normalized"] = m_norm
    ig = implied_growth(ft.get("ev"), rev, m_norm, vcfg.get("discount_rate", 0.09),
                        vcfg.get("terminal_fcf_multiple", 18), vcfg.get("implied_growth_years", 10))
    ft["implied_growth"] = ig
    hist_g = ft.get("revenue_cagr_3y") if ft.get("revenue_cagr_3y") is not None else ft.get("revenue_growth_1y")
    exp_g = None
    if hist_g is not None:
        exp_g = _clip(hist_g, -0.2, 0.5)
        if ft.get("analyst_rev_growth_next") is not None:
            exp_g = 0.5 * exp_g + 0.5 * _clip(ft["analyst_rev_growth_next"], -0.2, 0.6)
    ft["expected_growth_near"] = exp_g
    if exp_g is not None:
        ft["expected_growth_10y"] = (exp_g + 0.03) / 2  # décroissance linéaire vers 3 %
        if ig is not None:
            ft["growth_gap"] = ft["expected_growth_10y"] - ig
    return ft


def drop_snapshot(f: Fundamentals, px: PriceSeries, date, adr_factor: float = 1.0) -> dict:
    """État de l'entreprise à une date passée (ex. au plus haut historique)."""
    d = np.datetime64(str(date)[:10], "D")
    rev, _ = f.ttm("revenue", d)
    op, _ = f.ttm("operating_income", d)
    sh = f.shares(d)
    mcap = market_cap_at(f, px, d, adr_factor)
    out = {"date": str(d), "revenue": rev, "shares": sh, "market_cap": mcap,
           "op_margin": (op / rev) if (op is not None and rev and rev > 0) else None}
    out["ps"] = (mcap / rev) if (mcap and rev and rev > 0) else None
    return out
