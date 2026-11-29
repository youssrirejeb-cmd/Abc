"""Analyse guidée : la grille de lecture appliquée automatiquement à une société,
avec, pour chaque point, ce qu'on regarde, pourquoi c'est important (la leçon)
et le résultat pour cette société, puis un verdict clair.

Verdict :
  ✅ Verse          : tous les points essentiels sont bons
  ⚠️ À surveiller   : un point faible ; investir seulement si tu y crois, sinon prendre la suivante
  ❌ Ne verse pas   : un point bloquant (l'entreprise va mal, risque trop élevé, potentiel trop faible)
"""
from __future__ import annotations

OK, WARN, KO = "✅", "⚠️", "❌"

GREEN_DROPS = {"compression_valorisation", "bulle_degonflee", "pas_de_baisse"}
ORANGE_DROPS = {"creux_cyclique", "pression_marges", "mixte", "indetermine"}
RED_DROPS = {"degradation_fondamentale", "detresse_financiere", "dilution"}
CHINA = {"China", "Hong Kong", "Macau"}
# Places souvent indisponibles chez les courtiers grand public britanniques
HARD_TO_BUY = (".KS", ".KQ", ".T", ".HK", ".SS", ".SZ", ".TW", ".NS", ".BO")


def _pct(x, signed=True):
    if x is None:
        return "n.d."
    return f"{x * 100:+.0f} %" if signed else f"{x * 100:.0f} %"


def analyze(details: dict, company: dict | None = None) -> dict:
    company = company or {}
    ft = details.get("features") or {}
    sc = details.get("score") or {}
    diag = details.get("diagnosis") or {}
    checks: list[dict] = []

    # 1. Note globale ------------------------------------------------------
    g = sc.get("global")
    st = OK if (g or 0) >= 70 else WARN if (g or 0) >= 60 else KO
    checks.append({
        "titre": "1. La note globale",
        "statut": st,
        "resultat": f"Score {g:.0f}/100." if g is not None else "Score indisponible.",
        "explication": ("Très bonne note : l'entreprise coche la plupart des critères (qualité, solidité, prix, croissance, "
                        "potentiel)." if st == OK else
                        "Note correcte mais pas excellente : certains critères sont moyens." if st == WARN else
                        "Note faible : trop de critères ne sont pas bons."),
        "lecon": "Le score résume une trentaine d'indicateurs. Au-dessus de 70, c'est très bien ; sous 60, prudence.",
    })

    # 2. Pourquoi le cours a baissé ---------------------------------------
    cat = diag.get("category")
    rev_chg = diag.get("revenue_change_since_ath")
    dd = ft.get("dd_ath")
    if cat in GREEN_DROPS:
        st = OK
        res = ("Pas de baisse importante." if cat == "pas_de_baisse" else
               f"Baisse de {_pct(dd, False)} depuis le sommet, alors que le chiffre d'affaires a évolué de {_pct(rev_chg)} : "
               "c'est le prix qui a baissé, pas l'entreprise.")
    elif cat in RED_DROPS:
        st = KO
        res = f"Baisse de {_pct(dd, False)} : {diag.get('label', '').lower()}. C'est l'entreprise elle-même qui va moins bien."
    else:
        st = WARN
        res = f"Baisse de {_pct(dd, False)} : {diag.get('label', 'cause non déterminée').lower()}."
    checks.append({
        "titre": "2. Pourquoi l'action a baissé", "statut": st, "resultat": res,
        "explication": {OK: "Bon signe : on achète une entreprise saine moins cher qu'avant.",
                        WARN: "À comprendre : la baisse peut être passagère (cycle, marges) ou durer.",
                        KO: "Mauvais signe : acheter une entreprise qui se dégrade, c'est le piège classique « ça a baissé "
                            "donc c'est pas cher »."}[st],
        "lecon": "Une forte baisse n'est une opportunité que si les ventes tiennent. Si le chiffre d'affaires recule, "
                 "l'action peut continuer à baisser.",
    })

    # 3. Santé de l'entreprise --------------------------------------------
    sub = []
    g3, g1 = ft.get("revenue_cagr_3y"), ft.get("revenue_growth_1y")
    sales_ok = (g3 > 0 and (g1 is None or g1 > -0.05)) if g3 is not None else (g1 is not None and g1 > 0)
    sub.append(("ventes en hausse", sales_ok,
                f"chiffre d'affaires {_pct(g3)}/an sur 3 ans, {_pct(g1)} sur 1 an"))
    om = ft.get("op_margin_change_3y")
    sub.append(("marges stables ou en hausse", om is None or om > -0.03,
                f"marge opérationnelle {om * 100:+.1f} pts sur 3 ans" if om is not None else "évolution des marges n.d."))
    fcf = ft.get("fcf")
    sub.append(("génère du cash", fcf is not None and fcf > 0,
                f"free cash flow {fcf / 1e6:,.0f} M$".replace(",", " ") if fcf is not None else "free cash flow n.d."))
    dil = ft.get("shares_cagr_3y")
    sub.append(("pas de dilution", dil is None or dil < 0.03,
                f"nombre d'actions {_pct(dil)}/an" if dil is not None else "nombre d'actions n.d."))
    nde = ft.get("net_debt_ebitda")
    sub.append(("dette maîtrisée", nde is None or nde < 3,
                "trésorerie nette (plus de cash que de dette)" if (nde is not None and nde < 0) else
                (f"dette nette / EBITDA {nde:.1f}x" if nde is not None and nde < 90 else "EBITDA négatif avec de la dette"
                 if nde is not None else "dette n.d.")))
    n_ok = sum(1 for _, ok, _ in sub if ok)
    st = OK if n_ok >= 4 else WARN if n_ok == 3 else KO
    checks.append({
        "titre": "3. La santé de l'entreprise", "statut": st,
        "resultat": f"{n_ok}/5 critères bons : " + " ; ".join(f"{'✓' if ok else '✗'} {lab} ({val})" for lab, ok, val in sub) + ".",
        "explication": {OK: "Entreprise en bonne santé : elle grandit, gagne de l'argent et ne s'endette pas.",
                        WARN: "Santé correcte avec un point faible à garder en tête.",
                        KO: "Plusieurs signaux faibles : l'entreprise est fragile."}[st],
        "lecon": "Une bonne entreprise long terme vend de plus en plus, garde ses marges, produit du cash, n'émet pas "
                 "sans cesse de nouvelles actions et n'est pas surendettée.",
    })

    # 4. Potentiel : que faut-il pour un x3 en 10 ans ----------------------
    rev = [r for r in (details.get("reverse_engineering") or [])
           if r.get("objectif") == "x3" and r.get("horizon") == 10 and r.get("jeu") == "hypothèses centrales"]
    scen = (details.get("scenarios") or {}).get("scenarios", {}).get("central", {}).get("horizons", {})
    c10 = scen.get("10") or scen.get(10) or {}
    if rev:
        v = rev[0]["verdict"]
        need = rev[0]["croissance_ca_requise"]
        m10 = c10.get("multiple") or 0
        res = (f"Pour tripler en 10 ans, le chiffre d'affaires devrait croître d'environ {_pct(need, False)}/an : jugé "
               f"« {v.lower()} ». Scénario central à 10 ans : x{m10:.1f}.")
        st = OK if v in ("Accessible", "Plausible") else WARN if v == "Exigeant" else KO
        # le scénario central doit lui aussi laisser une vraie marge de hausse
        if m10 > 8 or (need is not None and need < -0.02):
            # résultat hors norme : le modèle de marges est mal adapté (assureurs, distributeurs, holdings...)
            st = WARN
            res = (f"Estimation peu fiable pour ce type d'entreprise (scénario central x{m10:.1f} en 10 ans, hors norme) : "
                   "le potentiel ne peut pas être jugé automatiquement.")
        elif m10 < 1.3:
            st = KO if st != OK else WARN
        elif m10 < 2 and st == OK:
            st = WARN
    else:
        st, res = WARN, "Scénarios indisponibles (données insuffisantes)."
    checks.append({
        "titre": "4. Le potentiel de hausse", "statut": st, "resultat": res,
        "explication": {OK: "Un x3 en 10 ans demande une croissance réaliste et le scénario central laisse une vraie marge : "
                            "le potentiel est là.",
                        WARN: "Potentiel limité : soit un x3 demande une croissance élevée, soit le scénario central reste "
                              "modeste (moins de x2 en 10 ans).",
                        KO: "Même un x3 demanderait une croissance irréaliste : l'action est déjà chère par rapport à son avenir."}[st],
        "lecon": "On ne cherche pas seulement une bonne entreprise, mais une bonne entreprise dont le prix laisse de la "
                 "place à la hausse. « Accessible » ou « plausible » = d'autres sociétés de même taille l'ont déjà fait.",
    })

    # 5. Risques ------------------------------------------------------------
    rl = sc.get("risk_level")
    country = ft.get("country") or company.get("country")
    cov = sc.get("data_coverage") or 1
    flags = []
    if country in CHINA:
        flags.append("société chinoise (intervention de l'État, risque de radiation des ADR)")
    if cov < 0.6:
        flags.append("données incomplètes")
    if rl in ("Très élevé",):
        st = KO
    elif rl == "Élevé" or flags:
        st = WARN
    else:
        st = OK
    checks.append({
        "titre": "5. Les risques", "statut": st,
        "resultat": f"Niveau de risque : {rl or 'n.d.'}" + (" ; " + " ; ".join(flags) if flags else "") + ".",
        "explication": {OK: "Pas de risque particulier détecté (dette, volatilité, pays, taille).",
                        WARN: "Un risque particulier : n'investis que si tu l'acceptes en connaissance de cause.",
                        KO: "Risque trop élevé pour une stratégie qu'on garde 10-15 ans sans y toucher."}[st],
        "lecon": "Dans une stratégie « j'achète et je ne touche plus », on évite les sociétés qui peuvent faire faillite "
                 "ou être radiées : une perte de 100 % ne se rattrape pas.",
    })

    # 6. Pratique : l'acheter chez un courtier britannique --------------------
    t = details.get("features", {}).get("ticker") or company.get("ticker") or ""
    hard = any(t.endswith(sfx) for sfx in HARD_TO_BUY)
    st = WARN if hard else OK
    checks.append({
        "titre": "6. Peux-tu l'acheter facilement ?", "statut": st,
        "resultat": (f"{t} est cotée sur une place asiatique : souvent indisponible chez Trading 212 et les courtiers "
                     "grand public britanniques." if hard else f"{t} est cotée aux États-Unis ou en Europe : disponible "
                     "chez la plupart des courtiers (vérifie dans ton appli)."),
        "explication": "Si tu ne peux pas l'acheter, prends la société suivante de la liste." if hard else "Rien à signaler.",
        "lecon": "Vérifie toujours que l'action est disponible dans ton ISA et regarde les frais de change.",
    })

    # Verdict ----------------------------------------------------------------
    ko = [c for c in checks if c["statut"] == KO]
    warn = [c for c in checks if c["statut"] == WARN]
    blocking = [c for c in ko if c["titre"].startswith(("2.", "5."))]
    if blocking or len(ko) >= 2:
        verdict, label = KO, "Ne verse pas"
        raison = "Point(s) bloquant(s) : " + ", ".join(c["titre"][3:].lower() for c in (blocking or ko)) + "."
    elif ko or len(warn) >= 2:
        verdict, label = WARN, "À surveiller"
        raison = ("Un point faible : " + ko[0]["titre"][3:].lower() + ". Prends la suivante, sauf si tu y crois vraiment."
                  if ko else "Plusieurs points moyens : " + ", ".join(c["titre"][3:].lower() for c in warn) + ".")
    else:
        verdict, label = OK, "Verse"
        raison = ("Tous les points essentiels sont bons." if not warn else
                  "Points essentiels bons ; à garder en tête : " + ", ".join(c["titre"][3:].lower() for c in warn) + ".")
    import re
    summary = company.get("summary") or ""
    m = re.search(r"(?<!\bInc)(?<!\bCorp)(?<!\bLtd)(?<!\bCo)(?<!\bplc)(?<!\bN\.V)(?<!\bS\.A)\.\s+[A-Z]", summary)
    first = (summary[: m.start() + 1] if m and m.start() > 40 else summary[:300]).strip()
    return {"checks": checks, "verdict": verdict, "verdict_label": label, "raison": raison,
            "activite": first[:400]}
