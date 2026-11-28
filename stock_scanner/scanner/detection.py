"""Module 6 : détection des opportunités et classification par profil.

Profils :
  A — Leader temporairement délaissé
  B — Potentiel sous-estimé par le marché (profil « Nvidia 2014-2015 »)
  C — Entreprise en transformation
  D — Future entreprise dominante
  E — Opportunité de récupération
  F — Retournement (CA qui réaccélère après des années de baisse)
"""
from __future__ import annotations

PROFILE_LABELS = {
    "A": "A · Leader délaissé",
    "B": "B · Potentiel sous-estimé",
    "C": "C · En transformation",
    "D": "D · Future dominante",
    "E": "E · Récupération",
    "F": "F · Retournement",
}


def _g(d, k, default=None):
    v = d.get(k)
    return default if v is None else v


def classify_profiles(ft: dict, sc: dict, diag: dict, cfg: dict) -> list[dict]:
    p = cfg["detection"]["profiles"]
    s = sc["subscores"]
    out: list[dict] = []
    dd = _g(ft, "dd_ath", 0)
    mcap = _g(ft, "market_cap", 0)
    structural = diag.get("is_structural", False)
    # secteur financier : les ratios de marge / croissance du CA ne sont pas comparables
    financial = (ft.get("sector") or "") in (cfg.get("financial_sectors") or [])

    c = p["A_leader_delaisse"]
    if (dd >= c["min_drawdown"] and _g(s, "quality", 0) >= c["min_quality"] and _g(s, "moat", 0) >= c["min_moat"]
            and mcap >= c["min_market_cap"] and not structural):
        out.append({"code": "A", "why": f"Leader (avantage concurrentiel {s['moat']:.0f}/100, qualité {s['quality']:.0f}/100) "
                                       f"en baisse de {dd * 100:.0f} % sans dégradation structurelle identifiée."})

    c = p["B_potentiel_sous_estime"]
    if (not financial and mcap >= c["min_market_cap"] and _g(s, "potential", 0) >= c["min_potential"] and _g(s, "quality", 0) >= c["min_quality"]
            and _g(s, "valuation", 0) >= c["min_valuation"] and _g(ft, "theme_tailwind", 0) >= c["min_theme_tailwind"]
            and _g(ft, "growth_gap", -1) >= c["min_growth_gap"]):
        out.append({"code": "B", "why": (
            f"Société établie ({mcap / 1e9:.0f} Md$) exposée à un thème porteur (vent porteur {ft['theme_tailwind']:.2f}), "
            f"rentable et dont le cours n'intègre qu'une croissance implicite de {ft['implied_growth'] * 100:.1f} %/an "
            f"contre {ft['expected_growth_10y'] * 100:.1f} % attendus.")})

    c = p["C_transformation"]
    accel = _g(ft, "revenue_acceleration", 0)
    mexp = _g(ft, "op_margin_change_3y", 0)
    # transformation = accélération ET marges qui ne se dégradent pas, ou forte expansion des marges seule
    accel_ok = accel >= c["min_revenue_acceleration"] and mexp >= c["min_margin_expansion"]
    margin_ok = mexp >= c.get("min_margin_expansion_alone", 0.10) and _g(ft, "revenue_growth_1y", 0) > 0.05
    if (not financial and (accel_ok or margin_ok)
            and _g(ft, "theme_tailwind", 0) >= c["min_theme_tailwind"] and not structural
            and _g(ft, "revenue_growth_1y", -1) > 0):
        out.append({"code": "C", "why": f"Activité en mutation : accélération du CA {accel * 100:+.0f} pts, marge op. "
                                       f"{mexp * 100:+.1f} pts sur 3 ans, sur un thème porteur."})

    c = p["D_future_dominante"]
    if (not financial and _g(s, "growth", 0) >= c["min_growth"] and _g(s, "moat", 0) >= c["min_moat"]
            and _g(ft, "gross_margin", 0) >= c["min_gross_margin"] and _g(ft, "revenue_cagr_3y", 0) >= c["min_revenue_cagr_3y"]):
        out.append({"code": "D", "why": f"Croissance forte et durable ({ft['revenue_cagr_3y'] * 100:.0f} %/an sur 3 ans) avec "
                                       f"marge brute de {ft['gross_margin'] * 100:.0f} % : position potentiellement dominante."})

    c = p["E_recuperation"]
    if (dd >= c["min_drawdown"] and _g(s, "strength", 0) >= c["min_strength"] and _g(s, "quality", 0) >= c["min_quality"]
            and _g(ft, "revenue_growth_1y", -1) >= c["min_revenue_growth_1y"] and not structural
            and _g(s, "valuation", 100) >= c.get("min_valuation", 0)):
        out.append({"code": "E", "why": f"Qualité correcte et bilan solide (solidité {s['strength']:.0f}/100) malgré une chute de "
                                       f"{dd * 100:.0f} % : cause diagnostiquée « {diag.get('label', 'n.d.')} »."})

    c = p.get("F_retournement")
    if c:
        g1 = _g(ft, "revenue_growth_1y")
        prev3 = _g(ft, "revenue_cagr_prev_3y")
        downs = _g(ft, "revenue_down_years_prior", 0)
        om1 = _g(ft, "op_margin_change_1y")
        rnd1 = _g(ft, "rnd_change_1y")
        rnd3 = _g(ft, "rnd_change_3y")
        rnd_int = _g(ft, "rnd_intensity", 0)
        cash_ok = (_g(ft, "net_debt_ebitda", 99) <= c["max_net_debt_ebitda"]
                   or _g(ft, "cash_runway_years", 0) >= c["min_cash_runway_years"]
                   or (_g(ft, "fcf", -1) > 0 and _g(ft, "current_ratio", 0) >= 1.2))
        # R&D maintenue : pas de coupe récente, et pas de coupe forte sur 3 ans — sauf si elle repart nettement à la hausse
        rnd_kept = (rnd1 is not None and rnd1 >= c["min_rnd_change_1y"]
                    and (rnd3 is None or rnd3 >= c["min_rnd_change_3y"] or rnd1 >= c.get("rnd_regrowth_1y", 0.05))
                    and rnd_int >= c["min_rnd_intensity"])
        if (g1 is not None and g1 >= c["min_revenue_growth_1y"]
                and ((prev3 is not None and prev3 <= c["max_prior_revenue_cagr_3y"]) or downs >= c["min_down_years"])
                and om1 is not None and om1 >= c["min_op_margin_change_1y"]
                and rnd_kept and cash_ok and _g(ft, "current_ratio", 0) >= c["min_current_ratio"]):
            out.append({"code": "F", "why": (
                f"Retournement : CA {g1 * 100:+.0f} % sur 1 an après une période de baisse "
                f"({'n.d.' if prev3 is None else f'{prev3 * 100:+.0f} %/an'} sur les 3 années précédentes, "
                f"{downs} année(s) de recul), marge opérationnelle {om1 * 100:+.1f} pts, R&D maintenue "
                f"({rnd1 * 100:+.0f} % sur 1 an, {rnd_int * 100:.0f} % du CA), trésorerie suffisante.")})
    return out


def is_opportunity(sc: dict, profiles: list[dict], cfg: dict) -> bool:
    d = cfg["detection"]
    risk = sc["subscores"].get("risk")
    return (sc["global"] >= d["min_global_score"]
            and (risk is None or risk <= d["max_risk_score"])
            and sc["data_coverage"] >= d["min_data_coverage"]
            and (len(profiles) > 0 or sc["global"] >= d["min_global_score"] + 10))


def drawdown_bucket(dd: float | None, levels: list[float]) -> str:
    if dd is None:
        return "n.d."
    lab = "< " + f"{levels[0] * 100:.0f} %"
    for lv in levels:
        if dd >= lv:
            lab = f"≥ {lv * 100:.0f} %"
    return lab
