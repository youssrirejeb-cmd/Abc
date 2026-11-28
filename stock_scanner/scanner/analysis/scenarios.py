"""Estimation du potentiel futur : scénarios pessimiste / central / optimiste à
5, 10 et 15 ans, et « ingénierie inverse » des conditions nécessaires pour un
x2, x3, x5 ou x10.

Garde-fous de réalisme :
  * la croissance décroît progressivement vers la croissance terminale ;
  * la marge nette cible est bornée par la marge brute (une société ne peut
    pas durablement dégager une marge nette supérieure à ~45 % de sa marge brute) ;
  * le PER de sortie dépend de la croissance restante (borné 10-35) ;
  * la probabilité d'atteindre une croissance donnée est comparée aux taux de
    base observés dans la base de données (combien de sociétés y sont
    effectivement parvenues) ;
  * une capitalisation cible supérieure à 1,5x la plus grosse société actuelle
    est signalée comme irréaliste.
"""
from __future__ import annotations


import math

import numpy as np


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _growth_path(g0: float, g_term: float, years: int, fade_years: int) -> list[float]:
    path = []
    for y in range(1, years + 1):
        w = min(1.0, (y - 1) / max(1, fade_years))
        path.append(g0 * (1 - w) + g_term * w)
    return path


def exit_pe(growth_next5: float, cfg: dict) -> float:
    """PER de sortie cohérent avec la croissance encore attendue."""
    return _clip(10 + 100 * max(0.0, growth_next5) * 1.0 + 5, cfg.get("pe_floor", 10), cfg.get("pe_cap", 35))


def build_scenarios(ft: dict, theme_tailwind: float, cfg: dict, largest_mcap: float | None = None) -> dict | None:
    rev, mcap = ft.get("revenue"), ft.get("market_cap")
    if not rev or rev <= 0 or not mcap or mcap <= 0:
        return None
    scfg = cfg["scenarios"]
    g_term = scfg.get("terminal_growth", 0.03)
    # Croissance historique « lissée » : 3, 5 et 10 ans, pour ne pas extrapoler un pic de cycle
    parts = [(w, ft.get(k)) for w, k in ((0.4, "revenue_cagr_3y"), (0.3, "revenue_cagr_5y"), (0.3, "revenue_cagr_10y"))
             if ft.get(k) is not None]
    if parts:
        hist = sum(w * _clip(v, -0.10, 0.45) for w, v in parts) / sum(w for w, _ in parts)
    else:
        hist = ft.get("revenue_growth_1y") or 0.03
    analyst = ft.get("analyst_rev_growth_next")
    # Loi des grands nombres : plus le CA est élevé, plus la croissance soutenable est faible
    size_cap = float(np.interp(math.log10(max(rev, 1e6)), [8, 9, 10, 11, 11.5, 12], [0.40, 0.35, 0.28, 0.20, 0.15, 0.10]))
    g_cap = min(scfg.get("max_base_growth", 0.35), size_cap)
    base_g = _clip(hist, -0.10, g_cap)
    if analyst is not None:
        base_g = _clip(0.5 * base_g + 0.5 * _clip(analyst, -0.10, 0.50), -0.10, g_cap * 1.15)
    gm = ft.get("gross_margin")
    nm = ft.get("net_margin")
    nm = nm if nm is not None else (ft.get("op_margin") or 0) * 0.75
    mature = _clip((gm if gm is not None else 0.35) * scfg.get("margin_target_from_gross_margin", 0.45),
                   0.02, scfg.get("max_net_margin", 0.40))
    dil = _clip(ft.get("shares_cagr_3y") or 0.0, -0.03, 0.06)

    defs = {
        "pessimiste": {"g0": base_g * 0.5 - 0.02, "fade": 4, "margin": max(0.01, min(nm, mature) * 0.8) if nm > 0 else max(0.01, mature * 0.4),
                       "pe_adj": 0.8, "dil": dil + 0.01},
        "central": {"g0": base_g, "fade": 7, "margin": max(0.02, (max(nm, 0) + mature) / 2), "pe_adj": 1.0, "dil": dil},
        "optimiste": {"g0": min(base_g * 1.3 + 0.05 * theme_tailwind, g_cap * 1.4), "fade": 10, "margin": max(mature, nm), "pe_adj": 1.15,
                      "dil": dil - 0.005},
    }
    horizons = scfg.get("horizons", [5, 10, 15])
    cap_limit = (largest_mcap or 5e12) * scfg.get("largest_company_multiple", 1.5)
    out: dict = {"inputs": {"revenue": rev, "market_cap": mcap, "base_growth": base_g, "net_margin_now": nm,
                            "mature_margin": mature, "dilution": dil, "growth_cap": g_cap, "cap_limit": cap_limit}, "scenarios": {}}
    for name, d in defs.items():
        path = _growth_path(_clip(d["g0"], -0.15, 0.6), g_term, max(horizons) + 5, d["fade"])
        rows = {}
        for h in horizons:
            r_h = rev * float(np.prod([1 + g for g in path[:h]]))
            # marge : convergence linéaire vers la cible en ~h/2 ans
            m_h = nm + (d["margin"] - nm) * min(1.0, h / 7)
            g_next5 = float(np.mean(path[h:h + 5]))
            pe_h = exit_pe(g_next5, scfg) * d["pe_adj"]
            ni_h = r_h * m_h
            cap_h = ni_h * pe_h if ni_h > 0 else r_h * 0.5
            capped = cap_h > cap_limit
            cap_h = min(cap_h, cap_limit)  # plafond de réalisme
            cap_per_share = cap_h / ((1 + d["dil"]) ** h)  # dilution réduit la part de l'actionnaire actuel
            mult = cap_per_share / mcap
            rows[h] = {"revenue": r_h, "revenue_cagr": float((r_h / rev) ** (1 / h) - 1), "net_margin": m_h,
                       "pe": pe_h, "market_cap": cap_h, "multiple": mult,
                       "annual_return": (mult ** (1 / h) - 1) if mult > 0 else -1.0, "capped": capped}
        out["scenarios"][name] = {"assumptions": {"initial_growth": path[0], "fade_years": d["fade"],
                                                  "target_net_margin": d["margin"], "dilution": d["dil"]},
                                  "horizons": rows}
    return out


def reverse_engineer(ft: dict, scen: dict, cfg: dict, base_rates: dict | None = None,
                     largest_mcap: float | None = None) -> list[dict]:
    """Pour chaque objectif (x2, x3, x5, x10) et horizon : CA, marge et
    valorisation nécessaires, et réalisme de l'hypothèse."""
    if not scen:
        return []
    scfg = cfg["scenarios"]
    rev, mcap = scen["inputs"]["revenue"], scen["inputs"]["market_cap"]
    dil = scen["inputs"]["dilution"]
    central = scen["scenarios"]["central"]
    opt = scen["scenarios"]["optimiste"]
    cap_limit = (largest_mcap or 5e12) * scfg.get("largest_company_multiple", 1.5)
    rows = []
    for h in scfg.get("horizons", [5, 10, 15]):
        for x in scfg.get("targets", [2, 3, 5, 10]):
            target_cap = mcap * x * (1 + dil) ** h
            for label, sc in (("hypothèses centrales", central), ("hypothèses optimistes", opt)):
                m = sc["horizons"][h]["net_margin"]
                pe = sc["horizons"][h]["pe"]
                if m <= 0:
                    continue
                req_rev = target_cap / pe / m
                req_cagr = (req_rev / rev) ** (1 / h) - 1
                prob = base_rate_probability(base_rates, req_cagr, h, rev)
                if target_cap > cap_limit:
                    verdict = "Irréaliste (capitalisation supérieure à la plus grande entreprise mondiale x1,5)"
                elif req_cagr > 0.45:
                    verdict = "Irréaliste (croissance requise > 45 %/an)"
                elif prob is not None and prob < 0.02:
                    verdict = "Très improbable"
                elif prob is not None and prob < 0.08:
                    verdict = "Exigeant"
                elif prob is not None and prob < 0.25:
                    verdict = "Plausible"
                elif prob is not None:
                    verdict = "Accessible"
                else:
                    verdict = "Exigeant" if req_cagr > 0.15 else "Plausible"
                rows.append({"objectif": f"x{x}", "horizon": h, "jeu": label, "ca_requis": req_rev,
                             "croissance_ca_requise": req_cagr, "marge_nette": m, "per_sortie": pe,
                             "capitalisation_cible": target_cap, "taux_de_base": prob, "verdict": verdict})
    return rows


# -------------------------------------------------------------- taux de base
SIZE_BUCKETS = [(0, 1e8), (1e8, 1e9), (1e9, 1e10), (1e10, 5e10), (5e10, 1e15)]


def compute_base_rates(revenue_series: list[list[tuple]]) -> dict:
    """Distribution empirique des CAGR de CA sur 5/10/15 ans, par taille de départ.

    Remarque : la base ne contient que les sociétés encore cotées, ce qui
    surestime légèrement les taux (biais du survivant) ; les verdicts sont donc
    plutôt optimistes.
    """
    out: dict = {}
    for h in (5, 10, 15):
        buckets: dict[int, list[float]] = {i: [] for i in range(len(SIZE_BUCKETS))}
        for series in revenue_series:
            if len(series) < h + 1:
                continue
            vals = dict(series)
            years = sorted(vals)
            for y0 in years:
                y1 = y0 + h
                if y1 in vals and vals[y0] > 0 and vals[y1] > 0:
                    cagr = (vals[y1] / vals[y0]) ** (1 / h) - 1
                    for i, (lo, hi) in enumerate(SIZE_BUCKETS):
                        if lo <= vals[y0] < hi:
                            buckets[i].append(cagr)
                            break
        out[str(h)] = {str(i): sorted(v) for i, v in buckets.items() if len(v) >= 30}
    return out


def base_rate_probability(base_rates: dict | None, cagr: float, h: int, rev: float) -> float | None:
    if not base_rates:
        return None
    hb = base_rates.get(str(min((5, 10, 15), key=lambda x: abs(x - h))))
    if not hb:
        return None
    for i, (lo, hi) in enumerate(SIZE_BUCKETS):
        if lo <= rev < hi:
            arr = hb.get(str(i))
            if not arr:
                # repli : seau voisin
                for j in (i - 1, i + 1):
                    arr = hb.get(str(j))
                    if arr:
                        break
            if not arr:
                return None
            k = np.searchsorted(np.array(arr), cagr)
            return float(1 - k / len(arr))
    return None


def potential_label(scen: dict | None) -> str:
    if not scen:
        return "n.d."
    c10 = scen["scenarios"]["central"]["horizons"].get(10)
    if not c10:
        return "n.d."
    m = c10["multiple"]
    if m >= 5:
        return "x5+ (10 ans, central)"
    if m >= 3:
        return "x3-x5 (10 ans, central)"
    if m >= 2:
        return "x2-x3 (10 ans, central)"
    if m >= 1.3:
        return "x1,3-x2 (10 ans, central)"
    return "< x1,3 (10 ans, central)"
