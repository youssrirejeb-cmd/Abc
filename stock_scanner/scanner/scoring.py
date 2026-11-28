"""Module 5 : scoring.

Chaque sous-score (0-100) est une moyenne pondérée d'indicateurs convertis en
points par des fonctions linéaires par morceaux. Les indicateurs manquants
sont exclus et les poids renormalisés ; le taux de couverture est conservé
comme indice de confiance.

Chaque point attribué est accompagné d'une explication lisible.

Règle importante : la décote (baisse du cours) ne rapporte des points que si
la qualité et la solidité financière sont au rendez-vous, et elle est annulée
si la baisse est diagnostiquée comme structurelle.
"""
from __future__ import annotations

import math
from typing import Callable

import numpy as np
import pandas as pd


def lin(x: float | None, pts: list[tuple[float, float]]) -> float | None:
    """Interpolation linéaire par morceaux, bornée aux extrémités."""
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return float(np.interp(x, xs, ys))


def _pct(x):
    return "n.d." if x is None else f"{x * 100:.1f} %"


def _x(x):
    return "n.d." if x is None else f"{x:.1f}x"


def _num(v):
    """Convertit en float (les sources renvoient parfois du texte, ex. « Infinity ») ; None si invalide."""
    if v is None or isinstance(v, bool):
        return v
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(x) or math.isinf(x)) else x


class Component:
    __slots__ = ("key", "label", "weight", "fn", "fmt")

    def __init__(self, key: str, label: str, weight: float, fn: Callable, fmt: Callable = _pct):
        self.key, self.label, self.weight, self.fn, self.fmt = key, label, weight, fn, fmt


def _evaluate(ft: dict, comps: list[Component]) -> tuple[float | None, float, list[dict]]:
    tot_w = sum(c.weight for c in comps)
    acc, w_used, details = 0.0, 0.0, []
    for c in comps:
        v = _num(ft.get(c.key))
        try:
            p = c.fn(v, ft) if v is not None else None
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            p = None
        if p is None:
            details.append({"indicateur": c.label, "valeur": "n.d.", "points": None, "poids": c.weight})
            continue
        p = max(0.0, min(100.0, p))
        acc += p * c.weight
        w_used += c.weight
        details.append({"indicateur": c.label, "valeur": c.fmt(v), "points": round(p), "poids": c.weight})
    if w_used == 0:
        return None, 0.0, details
    return acc / w_used, w_used / tot_w, details


# --------------------------------------------------------------- sous-scores
QUALITY = [
    Component("gross_margin", "Marge brute", 2.0, lambda v, f: lin(v, [(0.1, 0), (0.3, 35), (0.5, 70), (0.7, 100)])),
    Component("op_margin", "Marge opérationnelle", 2.0, lambda v, f: lin(v, [(-0.1, 0), (0.0, 25), (0.15, 70), (0.3, 100)])),
    Component("roic", "Rentabilité des capitaux investis (ROIC)", 2.5, lambda v, f: lin(v, [(-0.05, 0), (0.05, 30), (0.15, 70), (0.3, 100)])),
    Component("fcf_margin", "Marge de free cash flow", 1.5, lambda v, f: lin(v, [(-0.1, 0), (0.0, 30), (0.1, 70), (0.25, 100)])),
    Component("revenue_consistency", "Régularité de la croissance (années en hausse / 5)", 1.0, lambda v, f: lin(v, [(0, 0), (0.6, 50), (1, 100)])),
    Component("shares_cagr_3y", "Évolution du nombre d'actions (dilution)", 1.0, lambda v, f: lin(v, [(-0.03, 100), (0.0, 80), (0.03, 40), (0.08, 0)])),
]

STRENGTH = [
    Component("net_debt_ebitda", "Dette nette / EBITDA", 3.0, lambda v, f: lin(v, [(-1, 100), (0, 90), (1.5, 70), (3, 40), (5, 10), (8, 0)]), _x),
    Component("interest_coverage", "Couverture des intérêts", 1.5, lambda v, f: lin(v, [(0, 0), (2, 30), (6, 70), (15, 100)]), _x),
    Component("current_ratio", "Ratio de liquidité courante", 1.0, lambda v, f: lin(v, [(0.6, 0), (1.0, 50), (1.5, 80), (2.5, 100)]), _x),
    Component("fcf", "Free cash flow positif", 1.5, lambda v, f: 100.0 if v > 0 else lin(f.get("cash_runway_years"), [(0.5, 0), (2, 30), (5, 60)]) or 0.0,
              lambda v: f"{v / 1e6:,.0f} M$"),
    Component("equity_ratio", "Fonds propres / actifs", 1.0, lambda v, f: lin(v, [(0.0, 0), (0.2, 40), (0.4, 80), (0.6, 100)])),
]

VALUATION = [
    Component("fcf_yield", "Rendement free cash flow", 2.0, lambda v, f: lin(v, [(-0.05, 0), (0.0, 20), (0.03, 50), (0.06, 80), (0.1, 100)])),
    Component("ev_sales", "EV / chiffre d'affaires (ajusté de la marge brute)", 1.5,
              lambda v, f: lin(v / max(0.15, f.get("gross_margin") or 0.3) if v is not None else None,
                               [(1, 100), (4, 75), (10, 45), (20, 20), (40, 0)]), _x),
    Component("pe", "PER (12 mois glissants)", 1.0, lambda v, f: lin(v, [(8, 100), (15, 80), (25, 55), (40, 30), (80, 0)]), _x),
    Component("forward_pe", "PER prévisionnel", 1.0, lambda v, f: lin(v, [(8, 100), (15, 80), (25, 55), (40, 30), (70, 0)]) if v > 0 else 0.0, _x),
    Component("ev_ebitda", "EV / EBITDA", 1.0, lambda v, f: lin(v, [(5, 100), (10, 75), (18, 50), (30, 20), (50, 0)]), _x),
    Component("ps_hist_pct", "P/S vs son historique 10 ans (percentile)", 1.5, lambda v, f: lin(v, [(0, 100), (0.25, 80), (0.5, 50), (0.85, 15), (1, 0)])),
    Component("peer_ev_sales_pct", "EV/CA vs concurrents du secteur (percentile)", 1.0, lambda v, f: lin(v, [(0, 100), (0.5, 50), (1, 0)])),
    Component("growth_gap", "Croissance attendue − croissance implicite dans le cours", 2.0,
              lambda v, f: lin(v, [(-0.10, 0), (-0.03, 30), (0.0, 50), (0.04, 75), (0.08, 100)])),
]

GROWTH = [
    Component("revenue_cagr_3y", "Croissance annuelle du CA sur 3 ans", 2.5, lambda v, f: lin(v, [(-0.05, 0), (0.0, 15), (0.1, 50), (0.2, 75), (0.35, 100)])),
    Component("revenue_growth_1y", "Croissance du CA sur 1 an", 1.5, lambda v, f: lin(v, [(-0.1, 0), (0.0, 20), (0.1, 50), (0.25, 80), (0.4, 100)])),
    Component("eps_cagr_3y", "Croissance du bénéfice par action sur 3 ans", 1.5, lambda v, f: lin(v, [(-0.1, 0), (0.0, 25), (0.15, 65), (0.3, 100)])),
    Component("op_margin_change_3y", "Évolution de la marge opérationnelle (3 ans)", 1.0, lambda v, f: lin(v, [(-0.1, 0), (0.0, 50), (0.05, 75), (0.12, 100)])),
    Component("analyst_rev_growth_next", "Croissance du CA attendue par les analystes (N+1)", 1.5, lambda v, f: lin(v, [(-0.05, 0), (0.05, 35), (0.15, 70), (0.3, 100)])),
]

POTENTIAL = [
    Component("theme_tailwind", "Exposition à un thème séculaire porteur", 3.0, lambda v, f: lin(v, [(0, 10), (0.5, 50), (0.8, 80), (1, 100)]), lambda v: f"{v:.2f}"),
    Component("rnd_intensity", "Intensité R&D (innovation)", 1.5, lambda v, f: lin(v, [(0, 20), (0.05, 45), (0.12, 75), (0.2, 100)])),
    Component("gross_margin", "Scalabilité (marge brute)", 1.0, lambda v, f: lin(v, [(0.2, 10), (0.4, 50), (0.6, 85), (0.75, 100)])),
    Component("growth_gap", "Potentiel non intégré par le marché (écart de croissance)", 2.0, lambda v, f: lin(v, [(-0.08, 0), (0.0, 50), (0.06, 100)])),
    Component("revenue_acceleration", "Accélération de la croissance", 1.0, lambda v, f: lin(v, [(-0.1, 10), (0.0, 45), (0.1, 80), (0.25, 100)])),
    Component("market_cap", "Marge de progression liée à la taille", 1.0,
              lambda v, f: lin(math.log10(max(v, 1e6)), [(8.5, 70), (9.5, 100), (10.5, 90), (11.5, 65), (12.3, 35), (12.7, 10)]),
              lambda v: f"{v / 1e9:,.1f} Md$"),
    Component("operating_leverage", "Levier opérationnel potentiel (marge brute − marge op.)", 1.0,
              lambda v, f: lin(v, [(0.0, 20), (0.2, 60), (0.4, 90), (0.6, 100)]) if (f.get("gross_margin") or 0) > 0.4 else 30.0),
    Component("eps_ltg", "Croissance long terme du BPA (consensus)", 1.0, lambda v, f: lin(v, [(0.0, 10), (0.1, 50), (0.2, 80), (0.3, 100)])),
]

MOAT = [
    Component("gross_margin", "Pouvoir de prix (marge brute)", 2.0, lambda v, f: lin(v, [(0.2, 0), (0.4, 45), (0.6, 80), (0.75, 100)])),
    Component("gross_margin_std_5y", "Stabilité de la marge brute (écart-type 5 ans)", 1.0, lambda v, f: lin(v, [(0.0, 100), (0.03, 75), (0.08, 30), (0.15, 0)])),
    Component("roic_years_above_12", "Années avec ROIC > 12 % (sur 5)", 1.5, lambda v, f: lin(v, [(0, 0), (3, 60), (5, 100)]), lambda v: f"{v}/5"),
    Component("industry_rank_pct", "Position dans son industrie (rang par CA)", 1.5, lambda v, f: lin(v, [(0, 100), (0.1, 85), (0.3, 55), (1, 10)])),
    Component("rnd_scale_pct", "Poids de la R&D vs concurrents", 1.0, lambda v, f: lin(v, [(0, 100), (0.2, 75), (0.5, 40), (1, 10)])),
]

CATALYSTS = [
    Component("revenue_acceleration", "Accélération du CA", 1.5, lambda v, f: lin(v, [(-0.05, 0), (0.0, 30), (0.08, 70), (0.2, 100)])),
    Component("op_margin_change_1y", "Amélioration des marges (1 an)", 1.5, lambda v, f: lin(v, [(-0.05, 0), (0.0, 35), (0.03, 70), (0.08, 100)])),
    Component("eps_revision_90d", "Révisions des estimations de BPA (90 j)", 1.5, lambda v, f: lin(v, [(-0.1, 0), (0.0, 40), (0.05, 75), (0.15, 100)])),
    Component("fundamentals_vs_price", "Fondamentaux en hausse, cours en retard", 1.5, lambda v, f: lin(v, [(-0.3, 0), (0.0, 40), (0.3, 80), (0.6, 100)])),
    Component("theme_tailwind", "Vent porteur sectoriel", 1.0, lambda v, f: lin(v, [(0, 0), (0.6, 60), (1, 100)]), lambda v: f"{v:.2f}"),
]

RISK = [  # points = niveau de RISQUE (100 = très risqué)
    Component("net_debt_ebitda", "Endettement", 2.0, lambda v, f: lin(v, [(-1, 0), (1, 15), (3, 50), (5, 85), (8, 100)]), _x),
    Component("cash_runway_years", "Autonomie financière si FCF négatif", 1.5, lambda v, f: lin(v, [(0.5, 100), (1.5, 70), (3, 40), (6, 15)]), lambda v: f"{v:.1f} ans"),
    Component("shares_cagr_3y", "Dilution", 1.0, lambda v, f: lin(v, [(0.0, 0), (0.03, 30), (0.08, 70), (0.15, 100)])),
    Component("vol_1y", "Volatilité du cours", 1.0, lambda v, f: lin(v, [(0.2, 0), (0.35, 30), (0.6, 70), (1.0, 100)])),
    Component("revenue_growth_1y", "Baisse du chiffre d'affaires", 1.0, lambda v, f: lin(v, [(-0.25, 100), (-0.1, 60), (0.0, 25), (0.1, 0)])),
    Component("op_margin", "Pertes opérationnelles", 1.0, lambda v, f: lin(v, [(-0.3, 100), (-0.05, 60), (0.05, 20), (0.15, 0)])),
    Component("market_cap", "Taille / liquidité", 0.7, lambda v, f: lin(math.log10(max(v, 1e6)), [(8.5, 90), (9.3, 55), (10, 25), (11, 5)]), lambda v: f"{v / 1e9:,.1f} Md$"),
    Component("regulatory_risk", "Risque réglementaire (secteur / pays)", 1.2, lambda v, f: v * 100, lambda v: f"{v:.2f}"),
    Component("valuation_risk", "Risque de valorisation (P/S élevé)", 1.0, lambda v, f: lin(v, [(2, 0), (8, 30), (20, 70), (40, 100)]), _x),
    Component("structural_flag", "Baisse structurelle diagnostiquée", 1.5, lambda v, f: 100.0 if v else 0.0, lambda v: "oui" if v else "non"),
]

# Score de RETOURNEMENT (profil F) : non inclus dans le score global, il sert à
# classer les sociétés en retournement entre elles (le score global pénalise
# naturellement les sociétés encore en pertes).
TURNAROUND = [
    Component("revenue_growth_1y", "Reprise du CA (1 an)", 2.0, lambda v, f: lin(v, [(0.0, 0), (0.05, 40), (0.15, 75), (0.3, 100)])),
    Component("revenue_acceleration", "Ampleur de la réaccélération", 1.5, lambda v, f: lin(v, [(0.0, 20), (0.1, 60), (0.25, 100)])),
    Component("op_margin_change_1y", "Remontée des marges (1 an)", 1.5, lambda v, f: lin(v, [(-0.02, 0), (0.0, 30), (0.03, 65), (0.08, 100)])),
    Component("gross_margin_change_3y", "Évolution de la marge brute (3 ans)", 1.0, lambda v, f: lin(v, [(-0.05, 0), (0.0, 50), (0.05, 100)])),
    Component("rnd_intensity", "R&D maintenue (en % du CA)", 1.5, lambda v, f: lin(v, [(0.02, 0), (0.08, 50), (0.15, 85), (0.2, 100)])),
    Component("rnd_change_1y", "Évolution de la R&D (1 an)", 1.0, lambda v, f: lin(v, [(-0.1, 0), (0.0, 50), (0.1, 100)])),
    Component("ps_hist_pct", "Valorisation basse vs historique", 1.5, lambda v, f: lin(v, [(0, 100), (0.3, 70), (0.7, 25), (1, 0)])),
    Component("ev_gross_profit", "EV / marge brute", 1.0, lambda v, f: lin(v, [(2, 100), (6, 70), (15, 30), (30, 0)]), _x),
    Component("cash_safety", "Sécurité financière (trésorerie / autonomie)", 2.0, lambda v, f: v * 100, lambda v: f"{v:.2f}"),
]

SUBSCORES = {
    "quality": ("Qualité", QUALITY),
    "strength": ("Solidité financière", STRENGTH),
    "valuation": ("Valorisation", VALUATION),
    "growth": ("Croissance", GROWTH),
    "potential": ("Potentiel futur", POTENTIAL),
    "moat": ("Avantage concurrentiel", MOAT),
    "catalysts": ("Catalyseurs", CATALYSTS),
    "risk": ("Risque", RISK),
}


def add_cross_sectional(df: pd.DataFrame) -> pd.DataFrame:
    """Indicateurs relatifs aux concurrents (même industrie, sinon secteur)."""
    df = df.copy()
    grp_key = df["industry"].fillna(df.get("sector")).fillna("Autre")
    sizes = grp_key.map(grp_key.value_counts())
    grp_key = grp_key.where(sizes >= 4, df.get("sector").fillna("Autre"))
    df["peer_group"] = grp_key
    df["industry_rank_pct"] = df.groupby("peer_group")["revenue"].rank(ascending=False, pct=True)
    df["rnd_scale_pct"] = df.groupby("peer_group")["rnd"].rank(ascending=False, pct=True)
    df["peer_ev_sales_pct"] = df.groupby("peer_group")["ev_sales"].rank(pct=True)
    df["peer_count"] = df.groupby("peer_group")["ticker"].transform("count")
    return df


def derived_inputs(ft: dict, cfg: dict) -> dict:
    ft = dict(ft)
    gm, om = ft.get("gross_margin"), ft.get("op_margin")
    if gm is not None and om is not None:
        ft["operating_leverage"] = gm - om
    g = ft.get("revenue_growth_1y")
    r1 = ft.get("ret_1y")
    if g is not None and r1 is not None:
        ft["fundamentals_vs_price"] = max(-1, min(1, g - r1))
    ft["regulatory_risk"] = max((cfg.get("regulatory_risk_by_sector") or {}).get(ft.get("sector") or "", 0.3),
                                (cfg.get("regulatory_risk_by_country") or {}).get(ft.get("country") or "", 0.0))
    ft["valuation_risk"] = ft.get("ps")
    # sécurité financière 0-1 (pour le score de retournement)
    fcf, runway, nde, cr = ft.get("fcf"), ft.get("cash_runway_years"), ft.get("net_debt_ebitda"), ft.get("current_ratio")
    if fcf is not None:
        safety = 0.6 if fcf > 0 else min(0.6, (runway or 0) / 5)
        if nde is not None:
            safety += 0.3 if nde <= 0 else (0.2 if nde < 2 else (0.1 if nde < 90 and nde < 4 else 0.0))
        safety += 0.1 if (cr or 0) >= 1.5 else 0.0
        ft["cash_safety"] = min(1.0, safety)
    return ft


def score_company(ft: dict, cfg: dict) -> dict:
    """Calcule tous les sous-scores et le score global d'une société."""
    scfg = cfg["scoring"]
    ft = derived_inputs(ft, cfg)
    res: dict = {"subscores": {}, "details": {}, "coverage": {}}
    for key, (label, comps) in SUBSCORES.items():
        s, cov, det = _evaluate(ft, comps)
        res["subscores"][key] = None if s is None else round(s, 1)
        res["coverage"][key] = round(cov, 2)
        res["details"][key] = det

    # Décote : uniquement si la qualité est là, et nulle si baisse structurelle
    dd = ft.get("dd_ath")
    q, st = res["subscores"]["quality"], res["subscores"]["strength"]
    disc_raw = lin(dd, [(0.0, 0), (0.3, 50), (0.5, 80), (0.7, 100)]) if dd is not None else None
    gate_ref = scfg.get("discount_quality_gate", 60)
    gate = None
    if q is not None and st is not None:
        gate = min(1.0, max(0.0, (0.6 * q + 0.4 * st) / gate_ref))
    disc = None if disc_raw is None else disc_raw * (gate if gate is not None else 0.5)
    if ft.get("structural_flag"):
        disc = 0.0
    res["subscores"]["discount"] = None if disc is None else round(disc, 1)
    res["details"]["discount"] = [{
        "indicateur": "Baisse depuis le plus haut historique", "valeur": _pct(dd),
        "points": None if disc_raw is None else round(disc_raw), "poids": 1,
    }, {
        "indicateur": "Filtre qualité (décote valorisée seulement si l'entreprise est solide)",
        "valeur": "n.d." if gate is None else f"x{gate:.2f}", "points": None, "poids": 0,
    }] + ([{"indicateur": "Baisse structurelle : décote annulée", "valeur": "oui", "points": 0, "poids": 0}]
          if ft.get("structural_flag") else [])
    res["coverage"]["discount"] = 1.0 if dd is not None else 0.0

    # Score global
    w = scfg["weights"]
    acc, wsum = 0.0, 0.0
    for k, wk in w.items():
        s = res["subscores"].get(k)
        if s is None:
            continue
        acc += (100 - s if k == "risk" else s) * wk
        wsum += wk
    glob = acc / wsum if wsum else 0.0
    if ft.get("structural_flag"):
        glob -= scfg.get("structural_decline_penalty", 15)
    creg = (cfg.get("regulatory_risk_by_country") or {}).get(ft.get("country") or "", 0.0)
    if creg:
        glob -= scfg.get("country_risk_penalty", 10) * creg  # ex. Chine : -7,5 points
    cov_all = float(np.mean([v for v in res["coverage"].values()]))
    # Données très incomplètes : on rapproche le score de 50 (prudence)
    if cov_all < 0.6:
        glob = 50 + (glob - 50) * (cov_all / 0.6)
    res["global"] = round(max(0.0, min(100.0, glob)), 1)
    res["data_coverage"] = round(cov_all, 2)
    risk = res["subscores"]["risk"]
    ts, tcov, tdet = _evaluate(ft, TURNAROUND)
    res["turnaround"] = None if ts is None else round(ts, 1)
    res["details"]["turnaround"] = tdet
    res["risk_level"] = ("n.d." if risk is None else "Faible" if risk < 30 else "Modéré" if risk < 50
                         else "Élevé" if risk < 70 else "Très élevé")
    res["explanation"] = explain(res, ft)
    return res


def explain(res: dict, ft: dict) -> list[str]:
    """Phrases expliquant le score : points forts et points faibles."""
    strong, weak = [], []
    for key, (label, _) in SUBSCORES.items():
        for d in res["details"].get(key, []):
            p = d.get("points")
            if p is None or d.get("poids", 0) == 0:
                continue
            if key == "risk":
                if p >= 70:
                    weak.append(f"⚠ {d['indicateur']} : {d['valeur']} (risque {p}/100)")
                continue
            if p >= 80 and d["poids"] >= 1.5:
                strong.append(f"✔ {label} — {d['indicateur']} : {d['valeur']} ({p}/100)")
            elif p <= 20 and d["poids"] >= 1.5:
                weak.append(f"✘ {label} — {d['indicateur']} : {d['valeur']} ({p}/100)")
    seen = set()
    out = []
    for s in strong[:8] + weak[:6]:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out
