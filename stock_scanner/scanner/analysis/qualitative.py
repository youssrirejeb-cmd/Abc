"""Analyse stratégique automatisée :
  * exposition aux thèmes séculaires (vents porteurs),
  * diagnostic des raisons d'une baisse du cours,
  * raisons de rebond / catalyseurs, risques identifiés.

Ces éléments sont dérivés des données (description d'activité, secteur,
évolution des fondamentaux). Ils ne remplacent pas la lecture des rapports
annuels : ils indiquent où regarder.
"""
from __future__ import annotations

import math
import re



def detect_themes(summary: str | None, industry: str | None, sector: str | None, themes_cfg: dict) -> dict:
    text = " " + " ".join(x for x in (summary, industry, sector) if isinstance(x, str) and x).lower() + " "
    text = re.sub(r"[\(\),;:]", " ", text)
    hits: dict[str, dict] = {}
    for name, th in (themes_cfg or {}).items():
        n = 0
        found = []
        for kw in th.get("keywords", []):
            k = kw.lower()
            c = text.count(k)
            if c:
                n += c
                found.append(kw.strip())
        if n:
            hits[name] = {"tailwind": float(th.get("tailwind", 0.5)), "matches": n, "keywords": found}
    if not hits:
        return {"themes": {}, "tailwind": 0.0}
    # Exposition : thème le plus fort, renforcé si plusieurs mentions/thèmes
    ranked = sorted(hits.items(), key=lambda kv: kv[1]["tailwind"] * min(1.0, 0.5 + 0.25 * kv[1]["matches"]),
                    reverse=True)
    top = ranked[0][1]
    strength = top["tailwind"] * min(1.0, 0.55 + 0.15 * top["matches"])
    if len(ranked) > 1:
        strength = min(1.0, strength + 0.05 * (len(ranked) - 1))
    return {"themes": dict(ranked), "tailwind": round(strength, 3)}


def _fmt_pct(x, signed=True):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n.d."
    return f"{x * 100:+.0f} %" if signed else f"{x * 100:.0f} %"


def is_cyclical(sector, industry, cfg) -> bool:
    if sector and sector in (cfg.get("cyclical_sectors") or []):
        return True
    ind = (industry or "").lower()
    return any(k in ind for k in (cfg.get("cyclical_industries_keywords") or []))


def diagnose_drop(ft: dict, snap_ath: dict | None, cfg: dict, sector=None, industry=None) -> dict:
    """Explique pourquoi le cours a baissé depuis son plus haut.

    Décomposition : Δln(cours) = Δln(CA) + Δln(P/S) − Δln(nombre d'actions)
    puis classification : compression de valorisation, bulle dégonflée,
    creux cyclique, dégradation fondamentale, dilution, détresse financière.
    """
    dd = ft.get("dd_ath")
    if dd is None or dd < 0.20:
        return {"category": "pas_de_baisse", "label": "Pas de baisse significative", "is_structural": False,
                "explanations": []}
    out: dict = {"drawdown": dd, "ath_date": ft.get("ath_date"), "explanations": []}
    expl = out["explanations"]
    rev_now, rev_ath = ft.get("revenue"), (snap_ath or {}).get("revenue")
    ps_now, ps_ath = ft.get("ps"), (snap_ath or {}).get("ps")
    om_now, om_ath = ft.get("op_margin"), (snap_ath or {}).get("op_margin")
    decomposition = {}
    if rev_now and rev_ath and ps_now and ps_ath and rev_ath > 0 and ps_ath > 0:
        d_price = math.log(max(1e-6, 1 - dd))
        d_rev = math.log(rev_now / rev_ath)
        d_mult = math.log(ps_now / ps_ath)
        d_sh = d_price - d_rev - d_mult  # résidu = effet nombre d'actions (dilution > 0 => négatif)
        decomposition = {"price": d_price, "revenue": d_rev, "multiple": d_mult, "shares": d_sh}
        out["decomposition"] = decomposition
        out["ps_at_ath"], out["ps_now"] = ps_ath, ps_now
        out["revenue_change_since_ath"] = rev_now / rev_ath - 1
    rev_chg = out.get("revenue_change_since_ath")
    om_chg = (om_now - om_ath) if (om_now is not None and om_ath is not None) else None
    out["op_margin_change_since_ath"] = om_chg
    cyc = is_cyclical(sector, industry, cfg)
    nde = ft.get("net_debt_ebitda")
    fcf = ft.get("fcf")
    runway = ft.get("cash_runway_years")
    distress = ((nde is not None and 5 < nde < 90)                                  # dette lourde vs EBITDA positif
                or (fcf is not None and fcf < 0 and runway is not None and runway < 2)  # < 2 ans de trésorerie
                or (nde is not None and nde >= 90 and fcf is not None and fcf <= 0
                    and (runway is None or runway < 3)))                             # EBITDA négatif, dette et cash burn
    dilution = (ft.get("shares_cagr_3y") or 0) > 0.08
    if decomposition:
        expl.append(f"Baisse de {dd * 100:.0f} % depuis le plus haut du {ft.get('ath_date')}.")
        expl.append(f"Chiffre d'affaires depuis le sommet : {_fmt_pct(rev_chg)} ; multiple P/S passé de "
                    f"{ps_ath:.1f}x à {ps_now:.1f}x ({_fmt_pct(ps_now / ps_ath - 1)}).")
        if om_chg is not None:
            expl.append(f"Marge opérationnelle : {om_ath * 100:.1f} % → {om_now * 100:.1f} % "
                        f"({om_chg * 100:+.1f} pts).")
        if abs(decomposition["shares"]) > 0.05:
            expl.append(f"Effet nombre d'actions (dilution/rachats) : {_fmt_pct(math.exp(decomposition['shares']) - 1)}.")

    # Classification (ordre = gravité)
    if distress:
        cat, label, structural = "detresse_financiere", "Risque de détresse financière (dette / consommation de trésorerie)", True
    elif rev_chg is not None and rev_chg < -0.15 and (om_chg is None or om_chg < -0.05) and not cyc:
        cat, label, structural = "degradation_fondamentale", "Dégradation fondamentale (CA et marges en recul)", True
    elif rev_chg is not None and rev_chg < -0.10 and cyc:
        cat, label, structural = "creux_cyclique", "Creux de cycle probable (secteur cyclique, bilan à vérifier)", False
    elif dilution and decomposition and decomposition["shares"] < -0.15:
        cat, label, structural = "dilution", "Dilution importante des actionnaires", True
    elif decomposition and decomposition["multiple"] < -0.4 and (rev_chg or 0) > -0.05:
        if ps_ath and ps_ath > 15:
            cat, label = "bulle_degonflee", "Dégonflement d'une valorisation excessive (fondamentaux intacts)"
        else:
            cat, label = "compression_valorisation", "Compression du multiple / pessimisme du marché (fondamentaux intacts)"
        structural = False
    elif om_chg is not None and om_chg < -0.08:
        cat, label, structural = "pression_marges", "Pression sur les marges (à analyser : temporaire ou structurelle ?)", False
    elif not decomposition:
        cat, label, structural = "indetermine", "Cause non déterminable (données au sommet insuffisantes)", False
    else:
        cat, label, structural = "mixte", "Combinaison de facteurs (multiple et fondamentaux)", False
    out.update({"category": cat, "label": label, "is_structural": structural, "cyclical": cyc})
    return out


def rebound_reasons(ft: dict, diag: dict, themes: dict) -> list[str]:
    r: list[str] = []
    g1 = ft.get("revenue_growth_1y")
    if g1 is not None and g1 > 0.05 and (ft.get("dd_ath") or 0) > 0.3:
        r.append(f"Le chiffre d'affaires continue de croître ({_fmt_pct(g1)} sur 1 an) malgré la baisse du cours.")
    if (ft.get("op_margin_change_1y") or 0) > 0.02:
        r.append(f"Les marges s'améliorent ({ft['op_margin_change_1y'] * 100:+.1f} pts de marge opérationnelle sur 1 an).")
    if (ft.get("net_debt_ebitda") or 0) < 0:
        r.append("Trésorerie nette positive : la société peut traverser une période difficile et investir.")
    if ft.get("ps_hist_pct") is not None and ft["ps_hist_pct"] < 0.25:
        r.append(f"Valorisation (P/S) dans le quart bas de son historique sur 10 ans (percentile {ft['ps_hist_pct'] * 100:.0f}).")
    if (ft.get("growth_gap") or 0) > 0.03:
        r.append(f"Le cours n'intègre qu'une croissance implicite de {_fmt_pct(ft.get('implied_growth'))} par an, "
                 f"inférieure à la croissance attendue ({_fmt_pct(ft.get('expected_growth_10y'))} en moyenne sur 10 ans).")
    if themes.get("tailwind", 0) >= 0.6:
        names = ", ".join(list(themes.get("themes", {}).keys())[:3])
        r.append(f"Exposition à des thèmes porteurs : {names}.")
    if (ft.get("eps_revision_90d") or 0) > 0.03:
        r.append(f"Révisions haussières des BPA par les analystes ({_fmt_pct(ft['eps_revision_90d'])} sur 90 jours).")
    if diag.get("category") in ("compression_valorisation", "bulle_degonflee"):
        r.append("La baisse provient surtout du multiple, pas de l'activité : un retour de confiance peut suffire.")
    if diag.get("category") == "creux_cyclique":
        r.append("Secteur cyclique : historiquement, les creux de CA sont suivis de reprises si le bilan tient.")
    if (ft.get("shares_cagr_3y") or 0) < -0.02:
        r.append("Rachats d'actions réguliers (nombre d'actions en baisse).")
    return r


def catalysts(ft: dict, themes: dict) -> list[str]:
    c: list[str] = []
    if (ft.get("revenue_acceleration") or 0) > 0.05:
        c.append(f"Accélération de la croissance du CA ({ft['revenue_acceleration'] * 100:+.0f} pts vs moyenne 3 ans).")
    if (ft.get("op_margin_change_3y") or 0) > 0.05:
        c.append(f"Expansion des marges sur 3 ans ({ft['op_margin_change_3y'] * 100:+.1f} pts) : levier opérationnel.")
    if ft.get("analyst_rev_growth_next") is not None and ft["analyst_rev_growth_next"] > (ft.get("revenue_cagr_3y") or 0) + 0.05:
        c.append(f"Les analystes anticipent une accélération du CA l'an prochain ({_fmt_pct(ft['analyst_rev_growth_next'])}).")
    if (ft.get("eps_revision_90d") or 0) > 0.03:
        c.append("Révisions haussières récentes des estimations de bénéfices.")
    if (ft.get("revenue_growth_1y") or 0) > 0.1 and (ft.get("ret_1y") or 0) < 0:
        c.append("Résultats en amélioration alors que le cours a baissé sur 1 an (décalage cours / fondamentaux).")
    if themes.get("tailwind", 0) >= 0.7:
        c.append("Thème séculaire en accélération (" + ", ".join(list(themes["themes"].keys())[:2]) + ").")
    if (ft.get("rnd_intensity") or 0) > 0.15:
        c.append(f"Investissement R&D élevé ({ft['rnd_intensity'] * 100:.0f} % du CA) : pipeline de nouveaux produits.")
    return c


def risk_list(ft: dict, diag: dict, sector: str | None, cfg: dict) -> list[str]:
    r: list[str] = []
    nde = ft.get("net_debt_ebitda")
    if nde is not None and nde > 3:
        r.append(f"Endettement élevé : dette nette / EBITDA = {nde:.1f}x." if nde < 90 else "Dette avec EBITDA négatif.")
    if (ft.get("fcf") or 0) < 0:
        rw = ft.get("cash_runway_years")
        r.append("Consomme de la trésorerie (FCF négatif)" + (f" ; autonomie ≈ {rw:.1f} ans." if rw else "."))
    if (ft.get("shares_cagr_3y") or 0) > 0.04:
        r.append(f"Dilution : nombre d'actions {_fmt_pct(ft['shares_cagr_3y'])} par an sur 3 ans.")
    if (ft.get("revenue_growth_1y") or 0) < -0.05:
        r.append(f"CA en baisse sur 1 an ({_fmt_pct(ft['revenue_growth_1y'])}).")
    if (ft.get("vol_1y") or 0) > 0.6:
        r.append(f"Volatilité très élevée ({ft['vol_1y'] * 100:.0f} % annualisée).")
    if (ft.get("ps") or 0) > 20:
        r.append(f"Valorisation exigeante (P/S = {ft['ps']:.0f}x) : peu de marge d'erreur.")
    if (ft.get("goodwill_to_assets") or 0) > 0.4:
        r.append("Goodwill important (croissance par acquisitions, risque de dépréciation).")
    if (ft.get("sbc_intensity") or 0) > 0.15:
        r.append(f"Rémunération en actions élevée ({ft['sbc_intensity'] * 100:.0f} % du CA).")
    if diag.get("is_structural"):
        r.append("La baisse du cours semble refléter une détérioration structurelle : " + diag.get("label", ""))
    reg = (cfg.get("regulatory_risk_by_sector") or {}).get(sector or "", 0.3)
    if reg >= 0.5:
        r.append(f"Secteur à risque réglementaire notable ({sector}).")
    creg = (cfg.get("regulatory_risk_by_country") or {}).get(ft.get("country") or "", 0.0)
    if creg >= 0.45:
        r.append(f"Risque réglementaire / géopolitique lié au pays ({ft.get('country')}) : intervention de l'État, "
                 "structures juridiques (VIE), contrôle des capitaux, risque de radiation des ADR.")
    if sector in (cfg.get("financial_sectors") or []):
        r.append("Secteur financier : marges, dette et croissance du CA s'interprètent différemment ; score à lire avec "
                 "prudence (préférer valeur comptable, ROE, qualité du crédit).")
    if (ft.get("market_cap") or 0) < 1e9:
        r.append("Petite capitalisation : liquidité et visibilité plus faibles.")
    if ft.get("revenue") is None:
        r.append("Données de chiffre d'affaires indisponibles : analyse incomplète.")
    return r
