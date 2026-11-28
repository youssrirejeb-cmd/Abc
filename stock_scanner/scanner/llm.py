"""Analyse qualitative optionnelle par Claude (API Anthropic).

Les données gratuites ne contiennent ni la part de marché, ni la dépendance à
quelques clients, ni les risques réglementaires détaillés. Si une clé
ANTHROPIC_API_KEY est configurée (ou `ant auth login`), la fiche entreprise
peut générer une analyse stratégique à partir des chiffres calculés et de la
description de l'activité. Le résultat est mis en cache dans la base et
clairement étiqueté « généré par IA, à vérifier ».
"""
from __future__ import annotations

import logging

from .storage import Storage, now_iso

log = logging.getLogger("scanner.llm")

SYSTEM = (
    "Tu es un analyste financier indépendant, rigoureux et sceptique, qui aide un investisseur particulier "
    "à long terme (horizon 5-15 ans). Tu réponds en français, en Markdown, de façon factuelle. "
    "Tu distingues clairement ce qui vient des données fournies de ce qui vient de tes connaissances "
    "générales (qui peuvent être datées). Tu ne donnes pas de conseil d'achat ou de vente."
)

PROMPT = """Analyse stratégique de {name} ({ticker}) — secteur {sector}, industrie {industry}, pays {country}.

Description de l'activité :
{summary}

Indicateurs calculés par le scanner (données SEC / Yahoo, {as_of}) :
{metrics}

Diagnostic automatique de la baisse : {diag}
Profils détectés : {profiles}

Rédige les sections suivantes (5 lignes maximum chacune) :
1. **Position concurrentielle et part de marché** (principaux concurrents)
2. **Avantages concurrentiels** (technologie, coûts de changement, effets de réseau, échelle) et leur durabilité
3. **Dépendance à certains clients ou fournisseurs**
4. **Nouveaux produits / nouveaux marchés / catalyseurs** à 2-5 ans
5. **Risques réglementaires et technologiques**
6. **Pourquoi le marché pourrait sous-estimer (ou surestimer) l'entreprise**
7. **Points à vérifier** dans les rapports annuels (10-K / document d'enregistrement universel)
"""


def available() -> bool:
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def cached(store: Storage, ticker: str) -> dict | None:
    rows = store.query("SELECT created_at, model, content FROM llm_analyses WHERE ticker=?", (ticker,))
    return dict(rows[0]) if rows else None


def analyze(store: Storage, cfg: dict, company: dict, details: dict) -> str:
    import anthropic

    ft = details.get("features", {})
    keys = ["market_cap", "revenue", "revenue_growth_1y", "revenue_cagr_3y", "gross_margin", "op_margin",
            "fcf_margin", "rnd_intensity", "roic", "net_debt_ebitda", "ps", "pe", "ev_ebitda", "dd_ath",
            "implied_growth", "expected_growth_10y"]
    metrics = "\n".join(f"- {k}: {ft.get(k)}" for k in keys if ft.get(k) is not None)
    prompt = PROMPT.format(
        name=company.get("name"), ticker=company.get("ticker"), sector=company.get("sector"),
        industry=company.get("industry"), country=company.get("country"),
        summary=(company.get("summary") or "n.d.")[:4000], as_of=ft.get("as_of"), metrics=metrics,
        diag=details.get("diagnosis", {}).get("label"),
        profiles=", ".join(p["code"] for p in details.get("profiles", [])) or "aucun",
    )
    lcfg = cfg.get("llm", {})
    model = lcfg.get("model", "claude-opus-5-5")
    client = anthropic.Anthropic()
    try:
        with client.beta.messages.stream(
            model=model,
            max_tokens=int(lcfg.get("max_tokens", 16000)),
            system=SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": lcfg.get("effort", "medium")},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            msg = stream.get_final_message()
    except anthropic.AuthenticationError as exc:
        raise RuntimeError("Clé API Anthropic absente ou invalide (ANTHROPIC_API_KEY).") from exc
    except anthropic.RateLimitError as exc:
        raise RuntimeError("Limite de débit de l'API Anthropic atteinte, réessayez plus tard.") from exc
    except anthropic.APIStatusError as exc:
        raise RuntimeError(f"Erreur de l'API Anthropic ({exc.status_code}).") from exc
    except anthropic.APIConnectionError as exc:
        raise RuntimeError("Connexion à l'API Anthropic impossible.") from exc
    if msg.stop_reason == "refusal":
        raise RuntimeError("Le modèle a refusé cette demande.")
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    store.execute("INSERT OR REPLACE INTO llm_analyses(ticker, created_at, model, content) VALUES(?,?,?,?)",
                  (company["ticker"], now_iso(), msg.model, text))
    return text
