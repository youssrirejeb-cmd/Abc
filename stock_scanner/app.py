"""Module 8 : interface web locale (Streamlit).

Lancer :  streamlit run app.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from scanner import watchlist as wl  # noqa: E402
from scanner.config import load_config, resolve_path, save_local_overrides  # noqa: E402
from scanner.detection import PROFILE_LABELS  # noqa: E402
from scanner.storage import Storage  # noqa: E402

st.set_page_config(page_title="Scanner · futurs grands gagnants", page_icon="📈", layout="wide")


def _escape_dollars():
    """Streamlit interprète « $…$ » comme du LaTeX : on échappe les montants en $ du texte."""
    import functools

    from streamlit.delta_generator import DeltaGenerator

    for name in ("markdown", "caption", "success", "info", "warning", "error"):
        orig = getattr(DeltaGenerator, name)
        if getattr(orig, "_esc", False):
            continue

        def wrapper(self, body="", *a, _o=orig, **k):
            if isinstance(body, str):
                body = body.replace(r"\$", "$").replace("$", r"\$")
            return _o(self, body, *a, **k)

        wrapper._esc = True
        setattr(DeltaGenerator, name, wrapper)
        setattr(st, name, functools.partial(wrapper, st._main))


_escape_dollars()

SCORE_LABELS = {"quality": "Qualité", "strength": "Solidité", "valuation": "Valorisation", "growth": "Croissance",
                "potential": "Potentiel", "moat": "Avantage conc.", "discount": "Décote", "catalysts": "Catalyseurs",
                "risk": "Risque"}


@st.cache_resource
def get_store() -> Storage:
    cfg = load_config()
    return Storage(resolve_path(cfg["general"]["db_path"]))


def cfg() -> dict:
    return load_config()


def fmt_cap(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "n.d."
    return f"{v / 1e12:.2f} T$" if v >= 1e12 else f"{v / 1e9:.1f} Md$" if v >= 1e9 else f"{v / 1e6:.0f} M$"


def fmt_pct(v, signed=False):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "n.d."
    return f"{v * 100:+.1f} %" if signed else f"{v * 100:.1f} %"


def fmt_x(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "n.d."
    return f"{v:.1f}x"


@st.cache_data(ttl=60)
def load_scores(run_id: int | None) -> pd.DataFrame:
    df = get_store().scores_df(run_id)
    if not df.empty:
        df["profiles"] = df["profiles"].fillna("")
    return df


# ------------------------------------------------------------------ barre latérale
store = get_store()
C = cfg()
runs = store.runs_df()
done = runs[runs["status"] == "done"] if not runs.empty else runs
if "_goto" in st.session_state:
    st.session_state["page"] = st.session_state.pop("_goto")
with st.sidebar:
    st.title("📈 Scanner long terme")
    page = st.radio("Navigation", ["Tableau de bord", "Opportunités", "Fiche entreprise", "Watchlist", "Alertes",
                                   "Backtest", "Gagnants historiques", "Trading CFD", "Paramètres"],
                    key="page")
    run_id = None
    if not done.empty:
        opts = {f"#{r.run_id} — {str(r.started_at)[:16]}": int(r.run_id) for r in done.itertuples()}
        run_id = opts[st.selectbox("Analyse", list(opts))]
    st.divider()
    status = store.kv_get("pipeline_status") or {}
    if status.get("running"):
        tot = status.get("total") or 0
        st.info(f"⏳ {status.get('stage')} — {status.get('message', '')}")
        if tot:
            st.progress(min(1.0, status.get("done", 0) / tot))
        if st.button("Rafraîchir l'état"):
            st.rerun()
    else:
        if status:
            st.caption(f"Dernier état : {status.get('stage')} — {status.get('message', '')}")
        c1, c2 = st.columns(2)
        if c1.button("▶ Analyse complète", type="primary", help="Met à jour les données puis analyse tout l'univers"):
            log = open(resolve_path("data/run_ui.log"), "w")
            subprocess.Popen([sys.executable, str(ROOT / "run_scan.py"), "full"], cwd=ROOT, stdout=log, stderr=log)
            store.kv_set("pipeline_status", {"stage": "Démarrage", "running": True, "message": "", "done": 0, "total": 0})
            st.rerun()
        if c2.button("↻ Ré-analyser", help="Recalcule les scores sans retélécharger"):
            log = open(resolve_path("data/run_ui.log"), "w")
            subprocess.Popen([sys.executable, str(ROOT / "run_scan.py"), "analyze"], cwd=ROOT, stdout=log, stderr=log)
            store.kv_set("pipeline_status", {"stage": "Démarrage", "running": True, "message": "", "done": 0, "total": 0})
            st.rerun()
    st.caption("Outil d'aide à la décision, pas un conseil en investissement.")

df = load_scores(run_id)


def open_company(t: str, liste: list[str] | None = None):
    st.session_state["ticker"] = t
    st.session_state["fiche_select"] = t
    st.session_state["_goto"] = "Fiche entreprise"
    if liste:
        st.session_state["nav_list"] = list(liste)  # pour naviguer ◀ ▶ entre les sociétés de la liste


PROFILE_SHORT = {"A": "Leader délaissé", "B": "Potentiel sous-estimé", "C": "En transformation",
                 "D": "Future dominante", "E": "Rebond possible", "F": "Retournement"}


def profiles_text(codes) -> str:
    codes = [c for c in str(codes or "").split(",") if c in PROFILE_SHORT]
    return " · ".join(PROFILE_SHORT[c] for c in codes) if codes else "—"


def profiles_legend():
    with st.expander("ℹ️ Comment lire les profils ?"):
        st.markdown(
            "Un profil décrit **pourquoi** une société ressort, ce n'est pas une note. **Plus de lettres ne veut pas "
            "dire mieux** : une société peut cocher plusieurs cases à la fois (par exemple un leader qui a beaucoup "
            "baissé et dont le potentiel est sous-estimé). Pour comparer, regarde le **score**.\n\n"
            "- **A · Leader délaissé** : entreprise dominante et rentable, en forte baisse sans que l'activité se dégrade\n"
            "- **B · Potentiel sous-estimé** : le cas « Nvidia 2015 » : rentable, sur un thème porteur, et le cours "
            "suppose une croissance plus faible que ce que l'entreprise réalise\n"
            "- **C · En transformation** : la croissance accélère et les marges montent\n"
            "- **D · Future dominante** : forte croissance durable avec de très bonnes marges\n"
            "- **E · Rebond possible** : chute de plus de 50 % mais entreprise solide et pas trop chère\n"
            "- **F · Retournement** : le chiffre d'affaires repart après des années de baisse, R&D maintenue, "
            "trésorerie suffisante")


def clickable_table(table: pd.DataFrame, tickers: list[str], key: str, **kw):
    """Tableau où un clic sur une ligne ouvre directement la fiche de la société."""
    ev = st.dataframe(table, hide_index=True, use_container_width=True, on_select="rerun",
                      selection_mode="single-row", key=key, **kw)
    rows = ev.selection.rows if ev is not None and hasattr(ev, "selection") else []
    if rows:
        t = tickers[rows[0]]
        st.session_state.pop(key, None)  # évite de rouvrir la fiche en revenant sur la page
        open_company(t, tickers)
        st.rerun()


# =================================================================== PAGES
@st.cache_data(show_spinner=False, ttl=3600)
def satellites_cached(run_id, rules_json, exclude, conv):
    """Sélection du jour, recalculée seulement si l'analyse, les règles ou tes convictions changent."""
    from scanner import strategy as S
    from scanner.pipeline import make_context
    df_ = S.todays_selection(make_context(C), json.loads(rules_json), exclude, run_id)
    return df_, df_.attrs.get("watch", []), df_.attrs.get("rejected", [])


def page_dashboard():
    st.header("Tableau de bord")
    if df.empty:
        st.warning("Aucune analyse disponible. Cliquez sur « ▶ Analyse complète » dans la barre latérale "
                   "(premier lancement : 30 à 90 minutes pour plusieurs milliers de sociétés).")
        return
    opp = df[df["is_opportunity"] == 1]
    c = st.columns(5)
    c[0].metric("Sociétés analysées", f"{len(df):,}".replace(",", " "))
    c[1].metric("Opportunités détectées", len(opp))
    c[2].metric("Profil B (type Nvidia 2015)", int(df["profiles"].str.contains("B").sum()))
    c[3].metric("Profil F (retournement)", int(df["profiles"].str.contains("F").sum()))
    c[4].metric("Score médian", f"{df['global_score'].median():.0f}")

    st.subheader("🛰 Sélection satellites du jour (stratégie validée)")
    stc = C["strategy"]
    st.caption(f"Sociétés ≥ {stc['min_market_cap'] / 1e9:.0f} Md$, classement « {stc.get('rank', 'score')} », "
               f"filtre « {stc.get('filter', 'aucun')} », tendance « {stc['trend']} », "
               f"max {stc['max_per_sector']} par secteur, pas de déclin structurel"
               + (", hors Nasdaq-100 (déjà dans ton ETF)" if stc.get("exclude_nasdaq100_today", True) else "")
               + ". Ta note de conviction (watchlist) est prise en compte dans le classement.")
    try:
        rules = {"min_market_cap": stc["min_market_cap"], "trend": stc["trend"],
                 "max_per_sector": stc["max_per_sector"], "top_n": stc["top_n"],
                 "rank": stc.get("rank", "score"), "filter": stc.get("filter", "aucun")}
        conv = tuple(sorted((r["ticker"], r["conviction"]) for r in store.query("SELECT ticker, conviction FROM watchlist")))
        with st.spinner("Calcul de la sélection…"):
            sel, watch_l, rej_l = satellites_cached(run_id, json.dumps(rules, sort_keys=True),
                                                    stc.get("exclude_nasdaq100_today", True), conv)
        if not sel.empty:
            amt = st.number_input("Montant à investir", 500, 1_000_000, int(stc["amount"]), step=500, key="sat_amt")
            table = pd.DataFrame({
                "Verdict": sel["verdict"] + " " + sel["verdict_label"],
                "Ticker": sel["ticker"], "Société": sel["name"], "Secteur": sel["sector"],
                "Score": sel["score"].round(0), "Pourquoi elle ressort": sel["profiles"].map(profiles_text),
                "Capitalisation": sel["market_cap"].map(fmt_cap), "Baisse depuis le sommet": sel["drawdown"].map(fmt_pct),
                "Risque": sel["risk_level"], "Montant": round(amt / len(sel), 2)})
            st.caption("👉 **Clique sur une ligne** pour ouvrir la fiche de la société.")
            st.caption("Chaque société a passé l'**analyse guidée** (6 points) : les ❌ « Ne verse pas » sont écartées "
                       "automatiquement et remplacées par les suivantes ; les ✅ « Verse » passent en premier.")
            clickable_table(table, sel["ticker"].tolist(), "sat_table",
                            column_config={"Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f")})
            if watch_l or rej_l:
                with st.expander(f"Sociétés non retenues ({len(watch_l)} à surveiller, {len(rej_l)} écartées) et pourquoi"):
                    for r in rej_l:
                        st.markdown(f"❌ **{r['ticker']}** ({r.get('name') or ''}) — {r['raison']}")
                    for r in watch_l:
                        st.markdown(f"⚠️ **{r['ticker']}** ({r.get('name') or ''}) — {r['raison']}")
            profiles_legend()
    except Exception as exc:  # noqa: BLE001
        st.caption(f"Sélection indisponible : {exc}")

    st.subheader("Meilleures opportunités")
    top = opp.sort_values("global_score", ascending=False).head(15)
    show = pd.DataFrame({
        "Ticker": top["ticker"], "Société": top["name"], "Secteur": top["sector"],
        "Score": top["global_score"], "Score perso.": top["personal_score"],
        "Pourquoi elle ressort": top["profiles"].map(profiles_text), "Capitalisation": top["market_cap"].map(fmt_cap),
        "Baisse depuis le sommet": top["drawdown"].map(fmt_pct), "Risque": top["risk_level"],
        "Potentiel estimé": top["potential_label"]})
    st.caption("👉 Clique sur une ligne pour ouvrir la fiche.")
    clickable_table(show, top["ticker"].tolist(), "top_table",
                    column_config={"Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f"),
                                   "Score perso.": st.column_config.NumberColumn(format="%.0f")})

    c1, c2 = st.columns(2)
    base = opp if len(opp) else df
    sec = base["sector"].fillna("n.d.").value_counts().reset_index()
    sec.columns = ["Secteur", "Nombre"]
    c1.plotly_chart(px.pie(sec, names="Secteur", values="Nombre", hole=0.45, title="Opportunités par secteur"),
                    use_container_width=True)
    cty = base["country"].fillna("n.d.").value_counts().head(12).reset_index()
    cty.columns = ["Pays", "Nombre"]
    c2.plotly_chart(px.bar(cty, x="Nombre", y="Pays", orientation="h", title="Opportunités par pays"),
                    use_container_width=True)
    prof = {PROFILE_LABELS[k]: int(df["profiles"].str.contains(k).sum()) for k in PROFILE_LABELS}
    st.plotly_chart(px.bar(x=list(prof), y=list(prof.values()), labels={"x": "Profil", "y": "Sociétés"},
                           title="Sociétés par profil (toutes)"), use_container_width=True)
    st.plotly_chart(px.histogram(df, x="global_score", nbins=40, title="Distribution des scores globaux"),
                    use_container_width=True)


def page_opportunities():
    st.header("Tableau des opportunités")
    if df.empty:
        st.info("Aucune analyse disponible.")
        return
    with st.expander("Filtres", expanded=True):
        c = st.columns(4)
        only_opp = c[0].checkbox("Opportunités uniquement", value=True)
        min_score = c[1].slider("Score global minimal", 0, 100, 0)
        max_risk = c[2].slider("Risque maximal", 0, 100, 100)
        min_dd = c[3].slider("Baisse minimale depuis le sommet (%)", 0, 95, 0)
        c = st.columns(4)
        profs = c[0].multiselect("Profils", list(PROFILE_LABELS), format_func=lambda k: PROFILE_LABELS[k])
        sectors = c[1].multiselect("Secteurs", sorted(df["sector"].dropna().unique()))
        countries = c[2].multiselect("Pays", sorted(df["country"].dropna().unique()))
        cap_rng = c[3].select_slider("Capitalisation", ["0", "300M", "2Md", "10Md", "50Md", "200Md", "∞"], value=("0", "∞"))
        idx = st.radio("Indices", ["Tous", "S&P 500", "Nasdaq-100", "Hors S&P 500 et Nasdaq-100"], horizontal=True)
        sort_by = st.radio("Trier par", ["Score global", "Score personnalisé", "Score de retournement", "Potentiel",
                                         "Valorisation", "Baisse"], horizontal=True)
    capmap = {"0": 0, "300M": 3e8, "2Md": 2e9, "10Md": 1e10, "50Md": 5e10, "200Md": 2e11, "∞": 1e20}
    d = df.copy()
    if only_opp:
        d = d[d["is_opportunity"] == 1]
    d = d[(d["global_score"] >= min_score) & (d["risk"].fillna(0) <= max_risk) & (d["drawdown"].fillna(0) * 100 >= min_dd)]
    d = d[(d["market_cap"].fillna(0) >= capmap[cap_rng[0]]) & (d["market_cap"].fillna(0) <= capmap[cap_rng[1]])]
    if profs:
        d = d[d["profiles"].map(lambda s: any(p in s.split(",") for p in profs))]
    if sectors:
        d = d[d["sector"].isin(sectors)]
    if countries:
        d = d[d["country"].isin(countries)]
    if idx == "S&P 500":
        d = d[d["in_sp500"] == 1]
    elif idx == "Nasdaq-100":
        d = d[d["in_ndx"] == 1]
    elif idx.startswith("Hors"):
        d = d[(d["in_sp500"] != 1) & (d["in_ndx"] != 1)]
    key = {"Score global": "global_score", "Score personnalisé": "personal_score",
           "Score de retournement": "turnaround", "Potentiel": "potential",
           "Valorisation": "valuation", "Baisse": "drawdown"}[sort_by]
    d = d.sort_values(key, ascending=False, na_position="last")
    st.caption(f"{len(d)} sociétés")
    show = pd.DataFrame({
        "Ticker": d["ticker"], "Nom": d["name"], "Secteur": d["sector"], "Pays": d["country"],
        "Prix": d["price"].round(2), "Capitalisation": d["market_cap"].map(fmt_cap),
        "Baisse depuis sommet": (d["drawdown"] * 100).round(0), "Croissance CA 1 an": (d["revenue_growth"] * 100).round(1),
        "EV/CA": d["ev_sales"].round(1), "PER": d["pe"].round(1), "Score": d["global_score"],
        "Score perso.": d["personal_score"], "Retournement": d["turnaround"], "Qualité": d["quality"], "Valorisation": d["valuation"],
        "Potentiel": d["potential"], "Risque": d["risk_level"], "Profils": d["profiles"],
        "Potentiel estimé": d["potential_label"],
    })
    show["Profils"] = show["Profils"].map(profiles_text)
    st.caption("👉 Clique sur une ligne pour ouvrir la fiche.")
    st.download_button("Exporter en CSV", show.to_csv(index=False).encode("utf-8"), "opportunites.csv", "text/csv")
    clickable_table(show, show["Ticker"].tolist(), "opp_table", height=600,
                    column_config={"Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f"),
                                   "Baisse depuis sommet": st.column_config.NumberColumn(format="%.0f %%"),
                                   "Croissance CA 1 an": st.column_config.NumberColumn(format="%.1f %%")})
    profiles_legend()


def _scen_table(scen):
    rows = []
    for name, s in scen["scenarios"].items():
        for h, r in s["horizons"].items():
            rows.append({"Scénario": name, "Horizon (ans)": int(h), "CA": fmt_cap(r["revenue"]),
                         "Croissance CA/an": fmt_pct(r["revenue_cagr"]), "Marge nette": fmt_pct(r["net_margin"]),
                         "PER de sortie": f"{r['pe']:.0f}", "Capitalisation": fmt_cap(r["market_cap"]),
                         "Multiple": f"x{r['multiple']:.1f}", "Rendement annuel": fmt_pct(r["annual_return"])})
    return pd.DataFrame(rows)


def page_company():
    st.header("Fiche entreprise")
    tickers = sorted(df["ticker"].tolist()) if not df.empty else []
    default = st.session_state.get("ticker")
    nav = [x for x in st.session_state.get("nav_list", []) if x in tickers]
    if default in nav:
        i = nav.index(default)
        c = st.columns([1, 1, 4, 1])
        if c[0].button("← Retour à la liste"):
            st.session_state["_goto"] = "Tableau de bord"
            st.rerun()
        if c[1].button("◀ Précédente", disabled=i == 0):
            st.session_state["ticker"] = st.session_state["fiche_select"] = nav[i - 1]
            st.rerun()
        c[2].markdown(f"<div style='text-align:center;padding-top:6px'>Société <b>{i + 1}</b> sur <b>{len(nav)}</b> de ta liste</div>",
                      unsafe_allow_html=True)
        if c[3].button("Suivante ▶", disabled=i == len(nav) - 1):
            st.session_state["ticker"] = st.session_state["fiche_select"] = nav[i + 1]
            st.rerun()
    names = df.set_index("ticker")["name"].to_dict() if not df.empty else {}
    if st.session_state.get("fiche_select") not in tickers:
        st.session_state.pop("fiche_select", None)
    t = st.selectbox("Ou cherche une société (ticker ou nom)", tickers, key="fiche_select",
                     format_func=lambda x: f"{x} — {names.get(x) or ''}") if tickers else None
    if not t:
        st.info("Aucune analyse disponible.")
        return
    st.session_state["ticker"] = t
    det = store.score_details(t, run_id)
    comp = store.company(t) or {}
    if not det:
        st.warning("Détails indisponibles.")
        return
    ft, sc = det["features"], det["score"]
    st.subheader(f"{comp.get('name') or t} ({t})")
    st.caption(" · ".join(x for x in [comp.get("sector"), comp.get("industry"), comp.get("country"), comp.get("exchange"),
                                      "S&P 500" if comp.get("in_sp500") else None,
                                      "Nasdaq-100" if comp.get("in_ndx") else None] if x))
    c = st.columns(6)
    c[0].metric("Score global", f"{sc['global']:.0f}/100")
    conv = det.get("conviction") or {}
    c[1].metric("Score personnalisé", f"{conv['personal_score']:.0f}" if conv.get("personal_score") is not None else "—",
                help="Score global ajusté de votre note de conviction (watchlist)")
    c[2].metric("Cours", f"{ft.get('price', 0):.2f}")
    c[3].metric("Capitalisation", fmt_cap(ft.get("market_cap")))
    c[4].metric("Baisse depuis le sommet", fmt_pct(ft.get("dd_ath")))
    c[5].metric("Risque", sc.get("risk_level"))
    if det.get("profiles"):
        for p in det["profiles"]:
            st.success(f"**{PROFILE_LABELS.get(p['code'], p['code'])}** — {p['why']}")
        st.caption("Les profils expliquent pourquoi la société ressort ; plus de profils ne veut pas dire meilleure. "
                   "Pour comparer, regarde le score.")
    else:
        st.caption("Aucun profil détecté.")

    tabs = st.tabs(["🧭 Analyse guidée", "Scores", "Cours", "Finances", "Valorisation", "Concurrents", "Baisse & rebond",
                    "Scénarios", "Stratégie (IA)", "Watchlist"])
    with tabs[0]:
        from scanner.guide import analyze as guide
        g = guide(det, comp | {"ticker": t})
        box = {"✅": st.success, "⚠️": st.warning, "❌": st.error}[g["verdict"]]
        box(f"### {g['verdict']} Verdict : {g['verdict_label']}\n\n{g['raison']}")
        if g["activite"]:
            st.markdown(f"**Ce que fait l'entreprise** : {g['activite']}")
            st.caption(f"Secteur : {comp.get('sector') or 'n.d.'} · {comp.get('industry') or ''}")
        st.markdown("#### Les 6 points de l'analyse")
        for ch in g["checks"]:
            with st.container(border=True):
                st.markdown(f"**{ch['statut']} {ch['titre']}**")
                st.markdown(ch["resultat"])
                st.markdown(f"→ {ch['explication']}")
                st.caption(f"💡 Pourquoi on regarde ça : {ch['lecon']}")
        st.caption("Règle du verdict : ❌ si l'entreprise se dégrade ou si le risque est trop élevé, ou si deux points sont "
                   "mauvais ; ⚠️ si un point est mauvais ou deux sont moyens ; ✅ sinon. Les autres onglets donnent le détail.")
    with tabs[1]:
        subs = sc["subscores"]
        cats = [SCORE_LABELS[k] for k in subs if subs[k] is not None]
        vals = [subs[k] for k in subs if subs[k] is not None]
        fig = go.Figure(go.Scatterpolar(r=vals + vals[:1], theta=cats + cats[:1], fill="toself"))
        fig.update_layout(polar=dict(radialaxis=dict(range=[0, 100])), height=380, margin=dict(t=30, b=30))
        c1, c2 = st.columns([1, 1])
        c1.plotly_chart(fig, use_container_width=True)
        c2.markdown("**Pourquoi ce score ?**")
        for e in sc.get("explanation", []):
            c2.markdown(f"- {e}")
        c2.caption(f"Couverture des données : {sc['data_coverage'] * 100:.0f} % (indice de confiance)")
        if sc.get("turnaround") is not None:
            c2.caption(f"Score de retournement (profil F, hors score global) : {sc['turnaround']:.0f}/100")
        for key, label in list(SCORE_LABELS.items()) + [("turnaround", "Retournement (profil F)")]:
            dets = sc["details"].get(key, [])
            val = sc.get("turnaround") if key == "turnaround" else subs.get(key)
            with st.expander(f"{label} : {val if val is not None else 'n.d.'}"):
                st.dataframe(pd.DataFrame(dets), hide_index=True, use_container_width=True)
    with tabs[2]:
        dfp = store.load_prices(t)
        if dfp is not None:
            per = st.radio("Période", ["5 ans", "10 ans", "15 ans", "Max"], horizontal=True, index=1)
            yrs = {"5 ans": 5, "10 ans": 10, "15 ans": 15, "Max": 100}[per]
            sub = dfp[dfp.index >= dfp.index[-1] - pd.DateOffset(years=yrs)]
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=sub.index, y=sub["close"], name="Cours (ajusté des splits)"))
            fig.add_trace(go.Scatter(x=sub.index, y=sub["close"].cummax(), name="Plus haut", line=dict(dash="dot")))
            fig.update_yaxes(type="log")
            fig.update_layout(height=420, margin=dict(t=20))
            st.plotly_chart(fig, use_container_width=True)
            c = st.columns(6)
            for i, k in enumerate(["ret_1y", "ret_3y", "ret_5y", "ret_10y", "ret_15y", "max_dd_5y"]):
                c[i].metric({"ret_1y": "Perf. 1 an", "ret_3y": "3 ans", "ret_5y": "5 ans", "ret_10y": "10 ans",
                             "ret_15y": "15 ans", "max_dd_5y": "Drawdown max 5 ans"}[k], fmt_pct(ft.get(k)))
            st.caption(f"Plus haut historique : {ft.get('ath'):.2f} le {ft.get('ath_date')} · performances en rendement total "
                       f"(dividendes réinvestis).")
            splits = dfp[dfp["split"] > 0]["split"]
            if len(splits):
                st.caption("Splits : " + ", ".join(f"{d.date()} ({'reverse ' if v < 1 else ''}{v:g}:1)" for d, v in splits.items()))
    with tabs[3]:
        ann = pd.DataFrame(det.get("annual") or [])
        if not ann.empty:
            ann["année"] = ann["period_end"].str[:4]
            for col in ("gross_profit", "operating_income", "net_income", "fcf"):
                if col in ann and "revenue" in ann:
                    ann[f"m_{col}"] = ann[col] / ann["revenue"]
            fig = go.Figure()
            for col, name in [("revenue", "Chiffre d'affaires"), ("net_income", "Bénéfice net"), ("fcf", "Free cash flow")]:
                if col in ann:
                    fig.add_trace(go.Bar(x=ann["année"], y=ann[col] / 1e9, name=name))
            fig.update_layout(barmode="group", yaxis_title="Md$", height=380, margin=dict(t=20))
            st.plotly_chart(fig, use_container_width=True)
            fig = go.Figure()
            for col, name in [("m_gross_profit", "Marge brute"), ("m_operating_income", "Marge opérationnelle"),
                              ("m_net_income", "Marge nette"), ("m_fcf", "Marge FCF")]:
                if col in ann:
                    fig.add_trace(go.Scatter(x=ann["année"], y=ann[col] * 100, name=name, mode="lines+markers"))
            fig.update_layout(yaxis_title="%", height=330, margin=dict(t=20))
            st.plotly_chart(fig, use_container_width=True)
            if "shares" in ann:
                st.plotly_chart(px.line(ann, x="année", y="shares", title="Nombre d'actions (tel que publié, avant ajustement des splits)",
                                        markers=True), use_container_width=True)
        kv = {"CA (12 mois)": fmt_cap(ft.get("revenue")), "Croissance CA 1 an": fmt_pct(ft.get("revenue_growth_1y"), True),
              "CAGR CA 3 ans": fmt_pct(ft.get("revenue_cagr_3y"), True), "CAGR CA 5 ans": fmt_pct(ft.get("revenue_cagr_5y"), True),
              "Croissance BPA 3 ans": fmt_pct(ft.get("eps_cagr_3y"), True), "Marge brute": fmt_pct(ft.get("gross_margin")),
              "Marge opérationnelle": fmt_pct(ft.get("op_margin")), "Marge nette": fmt_pct(ft.get("net_margin")),
              "Free cash flow": fmt_cap(ft.get("fcf")), "ROIC": fmt_pct(ft.get("roic")), "R&D / CA": fmt_pct(ft.get("rnd_intensity")),
              "Trésorerie": fmt_cap(ft.get("cash")), "Dette": fmt_cap(ft.get("debt")),
              "Dette nette / EBITDA": fmt_x(ft.get("net_debt_ebitda")), "Évolution actions /an (3 ans)": fmt_pct(ft.get("shares_cagr_3y"), True)}
        st.dataframe(pd.DataFrame(kv.items(), columns=["Indicateur", "Valeur"]), hide_index=True)
    with tabs[4]:
        vh = pd.DataFrame(det.get("valuation_history") or [])
        if not vh.empty:
            metric = st.radio("Multiple", ["ps", "pe", "ev_ebitda", "ev_fcf"], horizontal=True,
                              format_func=lambda m: {"ps": "P/S", "pe": "PER", "ev_ebitda": "EV/EBITDA", "ev_fcf": "EV/FCF"}[m])
            if metric in vh and vh[metric].notna().any():
                fig = px.line(vh, x="date", y=metric, markers=True)
                med = vh[metric].median()
                fig.add_hline(y=med, line_dash="dot", annotation_text=f"médiane {med:.1f}")
                st.plotly_chart(fig, use_container_width=True)
        kv = {"P/S": fmt_x(ft.get("ps")), "EV/CA": fmt_x(ft.get("ev_sales")), "PER": fmt_x(ft.get("pe")),
              "PER prévisionnel": fmt_x(ft.get("forward_pe")), "EV/EBITDA": fmt_x(ft.get("ev_ebitda")),
              "EV/FCF": fmt_x(ft.get("ev_fcf")), "Rendement FCF": fmt_pct(ft.get("fcf_yield")),
              "P/S percentile historique 10 ans": fmt_pct(ft.get("ps_hist_pct")),
              "EV/CA percentile vs concurrents": fmt_pct(ft.get("peer_ev_sales_pct")),
              "Croissance implicite dans le cours (10 ans)": fmt_pct(ft.get("implied_growth")),
              "Croissance attendue (moyenne 10 ans)": fmt_pct(ft.get("expected_growth_10y")),
              "Écart de croissance": fmt_pct(ft.get("growth_gap"), True)}
        st.dataframe(pd.DataFrame(kv.items(), columns=["Indicateur", "Valeur"]), hide_index=True)
        st.caption("Croissance implicite : croissance annuelle du CA sur 10 ans nécessaire pour qu'un acheteur au prix actuel obtienne "
                   f"{C['valuation_model']['discount_rate'] * 100:.0f} %/an, avec une marge FCF normalisée de "
                   f"{fmt_pct(ft.get('fcf_margin_normalized'))} et un multiple de sortie de {C['valuation_model']['terminal_fcf_multiple']}x le FCF.")
    with tabs[5]:
        peers = pd.DataFrame(det.get("peers") or [])
        st.caption(f"Groupe de comparaison : {ft.get('peer_group')} ({ft.get('peer_count')} sociétés)")
        if not peers.empty:
            me = {"ticker": f"▶ {t}", **{k: ft.get(k) for k in peers.columns if k != "ticker"}}
            peers = pd.concat([pd.DataFrame([me]), peers])
            for col in ("market_cap", "revenue"):
                peers[col] = peers[col].map(fmt_cap)
            for col in ("revenue_growth_1y", "revenue_cagr_3y", "gross_margin", "op_margin", "dd_ath", "roic"):
                peers[col] = peers[col].map(fmt_pct)
            for col in ("ps", "ev_sales", "pe", "ev_ebitda"):
                peers[col] = peers[col].map(fmt_x)
            st.dataframe(peers, hide_index=True, use_container_width=True)
        st.markdown("**Avantages concurrentiels (indicateurs)**")
        for d in sc["details"].get("moat", []):
            st.markdown(f"- {d['indicateur']} : {d['valeur']} → {d['points'] if d['points'] is not None else 'n.d.'}/100")
        th = det.get("themes", {})
        if th.get("themes"):
            st.markdown("**Thèmes séculaires détectés** : " + ", ".join(
                f"{k} (vent porteur {v['tailwind']:.2f}, mots-clés : {', '.join(v['keywords'][:4])})" for k, v in th["themes"].items()))
    with tabs[6]:
        diag = det.get("diagnosis", {})
        cat = diag.get("category")
        verdict = {
            "compression_valorisation": ("🟢", "success", "Bon signe : l'entreprise va bien, c'est seulement son prix qui a baissé."),
            "bulle_degonflee": ("🟢", "success", "Plutôt bon signe : l'entreprise va bien, mais elle était très chère au sommet. "
                                                "Vérifie qu'elle n'est pas encore chère aujourd'hui (onglet Valorisation)."),
            "creux_cyclique": ("🟠", "warning", "À comprendre : secteur cyclique, les ventes ont baissé mais peuvent repartir."),
            "pression_marges": ("🟠", "warning", "À comprendre : les marges baissent. Temporaire ou durable ? Lis les risques."),
            "mixte": ("🟠", "warning", "Mélange de causes : à analyser au cas par cas."),
            "indetermine": ("⚪", "info", "Pas assez de données au moment du sommet pour expliquer la baisse."),
            "pas_de_baisse": ("⚪", "info", "Pas de baisse importante : rien à diagnostiquer."),
            "degradation_fondamentale": ("🔴", "error", "Mauvais signe : c'est l'entreprise elle-même qui va moins bien "
                                                       "(ventes et marges en recul). À éviter."),
            "detresse_financiere": ("🔴", "error", "Mauvais signe : trop de dette ou trésorerie qui fond. À éviter."),
            "dilution": ("🔴", "error", "Mauvais signe : beaucoup d'actions nouvelles émises, ta part se réduit. À éviter."),
        }.get(cat, ("⚪", "info", ""))
        st.markdown(f"### {verdict[0]} Verdict : {diag.get('label')}")
        if verdict[2]:
            getattr(st, verdict[1])(verdict[2])
        st.caption("C'est CE verdict qui compte (🟢 bon · 🟠 à comprendre · 🔴 à éviter). "
                   "Les couleurs du graphique ci-dessous indiquent seulement si chaque élément a monté ou baissé.")
        for e in diag.get("explanations", []):
            st.markdown(f"- {e}")
        dec = diag.get("decomposition")
        if dec:
            import math as _m
            real = {k: _m.exp(v) - 1 for k, v in dec.items()}
            labels = ["Chiffre d'affaires", "Prix payé par le marché (multiple P/S)", "Effet de la dilution sur le cours",
                      "Cours de l'action"]
            vals = [real["revenue"], real["multiple"], real["shares"], real["price"]]
            fig = go.Figure(go.Bar(
                x=labels, y=[v * 100 for v in vals],
                marker_color=["#8a8f98", "#8a8f98", "#8a8f98", "#4a7bd0"],
                text=[f"{v * 100:+.0f} %" for v in vals], textposition="outside"))
            fig.update_layout(title="Depuis le plus haut : qu'est-ce qui a bougé ? (variations réelles)", height=360,
                              yaxis_title="%", showlegend=False)
            st.plotly_chart(fig, use_container_width=True)
            st.caption("Lecture : si le chiffre d'affaires monte et que seul le « prix payé par le marché » baisse, l'entreprise "
                       "va bien et c'est son prix qui a baissé. Si le chiffre d'affaires baisse, c'est l'entreprise qui va moins "
                       "bien. « Effet de la dilution » : négatif si la société a émis des actions (ta part se réduit), positif si elle en a racheté.")
        if diag.get("is_structural"):
            st.error("La baisse semble structurelle : la décote n'est PAS considérée comme une opportunité.")
        c1, c2 = st.columns(2)
        c1.markdown("**Raisons d'un possible rebond**")
        for r in det.get("rebound_reasons") or ["Aucune raison objective détectée."]:
            c1.markdown(f"- {r}")
        c1.markdown("**Catalyseurs**")
        for r in det.get("catalysts") or ["Aucun catalyseur détecté."]:
            c1.markdown(f"- {r}")
        c2.markdown("**Risques**")
        for r in det.get("risks") or ["Aucun risque majeur détecté par les indicateurs."]:
            c2.markdown(f"- {r}")
    with tabs[7]:
        scen = det.get("scenarios")
        if not scen:
            st.info("Scénarios indisponibles (CA ou capitalisation manquants).")
        else:
            inp = scen["inputs"]
            st.caption(f"Base : CA {fmt_cap(inp['revenue'])}, capitalisation {fmt_cap(inp['market_cap'])}, croissance de départ "
                       f"{fmt_pct(inp['base_growth'])}, marge nette actuelle {fmt_pct(inp['net_margin_now'])}, marge mature plafonnée à "
                       f"{fmt_pct(inp['mature_margin'])}, dilution {fmt_pct(inp['dilution'], True)}/an.")
            st.dataframe(_scen_table(scen), hide_index=True, use_container_width=True)
            st.caption(f"Croissance de départ plafonnée à {fmt_pct(inp.get('growth_cap'))} selon la taille du CA (loi des grands "
                       f"nombres) ; capitalisation plafonnée à {fmt_cap(inp.get('cap_limit'))} (1,5x la plus grande entreprise actuelle).")
            st.markdown("#### Que faudrait-il pour un x2, x3, x5 ou x10 ?")
            rev = pd.DataFrame(det.get("reverse_engineering") or [])
            if not rev.empty:
                jeu = st.radio("Hypothèses de marge et de PER", sorted(rev["jeu"].unique()), horizontal=True)
                r = rev[rev["jeu"] == jeu].copy()
                r["ca_requis"] = r["ca_requis"].map(fmt_cap)
                r["capitalisation_cible"] = r["capitalisation_cible"].map(fmt_cap)
                r["croissance_ca_requise"] = r["croissance_ca_requise"].map(fmt_pct)
                r["marge_nette"] = r["marge_nette"].map(fmt_pct)
                r["per_sortie"] = r["per_sortie"].round(0)
                r["taux_de_base"] = r["taux_de_base"].map(lambda v: "n.d." if v is None or pd.isna(v) else f"{v * 100:.1f} %")
                st.dataframe(r.drop(columns=["jeu"]), hide_index=True, use_container_width=True)
                st.caption("Taux de base : part des sociétés de taille comparable de la base qui ont effectivement réalisé cette "
                           "croissance de CA sur la même durée (légèrement surestimé : sociétés disparues absentes).")
            st.markdown("**Ce qui pourrait empêcher le scénario optimiste**")
            for r_ in det.get("risks") or []:
                st.markdown(f"- {r_}")
    with tabs[8]:
        from scanner import llm
        cached = llm.cached(store, t)
        if cached:
            st.caption(f"Généré par IA ({cached['model']}) le {cached['created_at'][:10]} — à vérifier dans les rapports annuels.")
            st.markdown(cached["content"])
        if not llm.available():
            st.info("Installez le paquet `anthropic` et définissez ANTHROPIC_API_KEY pour activer l'analyse stratégique par IA.")
        elif st.button("Générer / régénérer l'analyse stratégique (IA)"):
            with st.spinner("Analyse en cours…"):
                try:
                    llm.analyze(store, C, comp | {"ticker": t}, det)
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.error(str(exc))
        if comp.get("summary"):
            with st.expander("Description de l'activité (Yahoo Finance)"):
                st.write(comp["summary"])
    with tabs[9]:
        cur = store.query("SELECT * FROM watchlist WHERE ticker=?", (t,))
        cur = dict(cur[0]) if cur else {}
        with st.form("wl_form"):
            conv_v = st.slider("Note de conviction personnelle", 1, 5, int(cur.get("conviction") or 3),
                               help="3 = neutre. Chaque point d'écart ajoute/retire "
                                    f"{C['scoring'].get('conviction_points_per_level', 4)} points au score personnalisé.")
            note = st.text_area("Note", cur.get("note") or "")
            target = st.number_input("Prix cible d'achat (alerte si le cours passe dessous, 0 = aucun)", value=float(cur.get("target_price") or 0))
            c1, c2 = st.columns(2)
            above = c1.number_input("Alerte si score ≥ (0 = aucune)", value=float(cur.get("alert_score_above") or 0))
            below = c2.number_input("Alerte si score ≤ (0 = aucune)", value=float(cur.get("alert_score_below") or 0))
            if st.form_submit_button("Enregistrer dans la watchlist", type="primary"):
                if cur:
                    wl.update(store, t, note=note, target_price=target or None, conviction=conv_v,
                              alert_score_above=above or None, alert_score_below=below or None)
                else:
                    wl.add(store, t, note, target or None, conv_v, sc["global"], ft.get("price"), below or None, above or None)
                st.success(f"Enregistré. Score personnalisé : {wl.personal_score(sc['global'], conv_v, C):.0f} "
                           "(appliqué au tableau dès maintenant et à chaque analyse).")
                store.execute("UPDATE scores SET conviction=?, personal_score=? WHERE run_id=? AND ticker=?",
                              (conv_v, wl.personal_score(sc["global"], conv_v, C), run_id, t))
                load_scores.clear()
        if cur and st.button("Retirer de la watchlist"):
            wl.remove(store, t)
            store.execute("UPDATE scores SET conviction=NULL, personal_score=? WHERE run_id=? AND ticker=?",
                          (sc["global"], run_id, t))
            load_scores.clear()
            st.rerun()
        hist = store.score_history(t)
        if len(hist) > 1:
            st.plotly_chart(px.line(hist, x="started_at", y=["global_score", "quality", "valuation", "potential", "risk"],
                                    title="Évolution des scores"), use_container_width=True)


def page_watchlist():
    st.header("Watchlist")
    d = wl.get_df(store)
    if d.empty:
        st.info("Watchlist vide. Ajoutez des sociétés depuis leur fiche (onglet « Watchlist »).")
        return
    show = d.copy()
    for col in ("drawdown", "perf_depuis_ajout"):
        if col in show:
            show[col] = show[col].map(fmt_pct)
    st.dataframe(show, hide_index=True, use_container_width=True,
                 column_config={"conviction": st.column_config.NumberColumn("Conviction (1-5)", format="%d ★")})
    st.caption("Le score personnalisé = score global + (conviction − 3) × "
               f"{C['scoring'].get('conviction_points_per_level', 4)} points. Le score objectif reste inchangé.")
    st.subheader("Modifier rapidement")
    c = st.columns(3)
    t = c[0].selectbox("Société", d["ticker"].tolist())
    conv_v = c[1].slider("Conviction", 1, 5, int(d.set_index("ticker").at[t, "conviction"] or 3))
    if c[2].button("Mettre à jour"):
        wl.update(store, t, conviction=conv_v)
        g = d.set_index("ticker").at[t, "global_score"] if "global_score" in d else None
        if g is not None and not pd.isna(g) and run_id:
            store.execute("UPDATE scores SET conviction=?, personal_score=? WHERE run_id=? AND ticker=?",
                          (conv_v, wl.personal_score(float(g), conv_v, C), run_id, t))
        load_scores.clear()
        st.rerun()
    if st.button("Ouvrir la fiche"):
        open_company(t)
        st.rerun()


def page_alerts():
    st.header("Alertes")
    a = store.query_df("SELECT id, created_at, ticker, kind, message, seen FROM alerts ORDER BY id DESC LIMIT 500")
    if a.empty:
        st.info("Aucune alerte. Les alertes apparaissent à partir de la deuxième analyse (comparaison avec la précédente).")
        return
    kinds = st.multiselect("Types", sorted(a["kind"].unique()))
    if kinds:
        a = a[a["kind"].isin(kinds)]
    st.dataframe(a, hide_index=True, use_container_width=True)
    if st.button("Tout marquer comme lu"):
        store.execute("UPDATE alerts SET seen=1")
        st.rerun()


def page_backtest():
    from scanner.backtest import list_backtests, load_backtest
    st.header("Backtest point-in-time")
    st.caption("« Si j'avais utilisé ce scanner il y a N ans… » — uniquement les données disponibles à chaque date.")
    b = C["backtest"]
    with st.form("bt"):
        c = st.columns(5)
        start = c[0].number_input("Année de début", 2010, 2025, int(b["start_year"]))
        end = c[1].number_input("Année de fin", 2010, 2026, int(b["end_year"]))
        top = c[2].number_input("Nombre de sociétés", 5, 100, int(b["top_n"]))
        mcap = c[3].selectbox("Capitalisation min.", [3e8, 1e9, 2e9, 1e10], index=1, format_func=fmt_cap)
        sel = c[4].selectbox("Sélection", ["score", "opportunities", "profile:B", "profile:F", "profile:A", "profile:E"],
                             format_func=lambda s: {"score": "Meilleurs scores", "opportunities": "Opportunités"}.get(s, s))
        track = st.text_input("Sociétés à suivre (rang à chaque date)", ", ".join(b.get("track_tickers", [])))
        go_ = st.form_submit_button("Lancer le backtest", type="primary")
    if go_:
        cmd = [sys.executable, str(ROOT / "run_scan.py"), "backtest", "--start", str(start), "--end", str(end),
               "--top", str(top), "--min-cap", str(mcap), "--selection", sel, "--track",
               *[x.strip().upper() for x in track.split(",") if x.strip()]]
        with st.spinner("Backtest en cours (plusieurs minutes pour un grand univers)…"):
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        if p.returncode != 0:
            st.error(p.stderr[-3000:])
        else:
            st.code(p.stdout[-4000:])
    lst = list_backtests(_ctx_like())
    if lst.empty:
        return
    bid = st.selectbox("Résultats", lst["id"].tolist(), format_func=lambda i: f"Backtest #{i} — "
                       + str(lst.set_index('id').at[i, 'created_at'])[:16])
    res = load_backtest(_ctx_like(), int(bid))
    if not res:
        return
    summ = pd.DataFrame(res["summary"]).T
    for col in ("cagr", "total_return", "max_drawdown", "volatility"):
        summ[col] = summ[col].map(fmt_pct)
    summ["sharpe"] = summ["sharpe"].map(lambda v: "n.d." if v is None or pd.isna(v) else f"{v:.2f}")
    st.subheader("Performance")
    st.dataframe(summ.rename(columns={"cagr": "Rendement annualisé", "total_return": "Rendement total",
                                      "max_drawdown": "Drawdown max", "volatility": "Volatilité", "sharpe": "Sharpe"}),
                 use_container_width=True)
    eq = pd.DataFrame({k: pd.Series(v) for k, v in res["equity"].items()})
    if not eq.empty:
        eq.index = pd.to_datetime(eq.index)
        st.plotly_chart(px.line(eq.sort_index(), log_y=True, title="Valeur du portefeuille (base 1)"), use_container_width=True)
    hs = res.get("hit_stats", {})
    c = st.columns(4)
    c[0].metric("Périodes battant le S&P 500", fmt_pct(hs.get("periodes_battant_sp500")))
    c[1].metric("Taux de réussite 5 ans vs S&P 500", fmt_pct(hs.get("taux_reussite_5y_vs_sp500")))
    c[2].metric("x2 / x5 / x10 en 5 ans", f"{hs.get('n_x2_5y', 0)} / {hs.get('n_x5_5y', 0)} / {hs.get('n_x10_5y', 0)}")
    c[3].metric("Radiations (perte totale)", hs.get("radiations_perte_totale", 0))
    st.json(hs, expanded=False)
    st.subheader("Simulation : chaque année X € sur les premiers du scanner")
    st.caption("Chaque année à la date de sélection, le montant est réparti à parts égales sur les N premières sociétés "
               "et les lignes sont CONSERVÉES jusqu'à aujourd'hui (pas de revente). Dividendes réinvestis, conversion en euros.")
    c = st.columns(4)
    amt = c[0].number_input("Montant par an (€)", 100, 1_000_000, 1000, step=500)
    topn = c[1].selectbox("Nombre de sociétés", [5, 10, 20], index=1)
    yrs = sorted({int(d[:4]) for d in res["dates"]})
    y0 = c[2].selectbox("Première année", yrs, index=yrs.index(2015) if 2015 in yrs else 0)
    y1 = c[3].selectbox("Dernière année", yrs, index=len(yrs) - 1)
    from scanner.simulation import simulate
    try:
        sim = simulate(_ctx_like(), int(bid), float(amt), int(topn), int(y0), int(y1))
    except Exception as exc:  # noqa: BLE001
        st.warning(f"Simulation impossible : {exc}")
        sim = None
    if sim and sim["summary"]:
        S = sim["summary"]
        cc = st.columns(len(sim["benchmarks"]) + 1)
        cc[0].metric("Scanner", f"{S['valeur']:,.0f} €".replace(",", " "), f"x{S['multiple']:.2f} · {S['taux_annuel'] * 100:.1f} %/an")
        for i, (n, b) in enumerate(sim["benchmarks"].items(), start=1):
            cc[i].metric(n, f"{b['valeur']:,.0f} €".replace(",", " "), f"x{b['multiple']:.2f} · {(b['taux_annuel'] or 0) * 100:.1f} %/an")
        st.caption(f"Investi : {S['investi']:,.0f} € · {S['lignes']} lignes : {S['en_hausse']} en hausse, {S['en_baisse']} en baisse, "
                   f"{S['x2_ou_plus']} ≥ x2, {S['x5_ou_plus']} ≥ x5, {S['x10_ou_plus']} ≥ x10, {S['perte_50_ou_plus']} à −50 % ou pire. "
                   + (f"Les 5 meilleures lignes font {S['part_du_gain_top5'] * 100:.0f} % du gain." if S.get("part_du_gain_top5") else ""))
        st.dataframe(sim["per_year"].round(2), hide_index=True, use_container_width=True)
        L = sim["lines"].copy()
        L["résultat"] = np.where(L["multiple"] >= 1, "hausse", "baisse")
        st.plotly_chart(px.scatter(L, x="annee", y="multiple", color="résultat", hover_name="ticker", log_y=True,
                                   hover_data=["nom", "investi", "valeur_aujourdhui"],
                                   title="Chaque ligne achetée : multiple de sa valeur aujourd'hui (échelle log)"),
                        use_container_width=True)
        st.dataframe(L.sort_values(["annee", "multiple"], ascending=[True, False]).round(2), hide_index=True,
                     use_container_width=True)
        st.caption("⚠ Les sociétés radiées sans historique de cours ne figurent pas dans la base (biais du survivant) : "
                   "les résultats réels auraient été un peu moins bons.")

    st.subheader("Rang des sociétés suivies")
    tr = pd.DataFrame(res.get("tracked") or [])
    if not tr.empty:
        st.dataframe(tr.drop(columns=["explication"], errors="ignore"), hide_index=True, use_container_width=True)
        focus = res.get("tracked_focus") or []
        for r in focus:
            with st.expander(f"{r['ticker']} au {r['date']} : rang {r.get('rang')} / {r.get('sur')}"):
                for e in r.get("explication") or [r.get("raison", "")]:
                    st.markdown(f"- {e}")
                if r.get("diagnostic"):
                    st.caption(f"Diagnostic : {r['diagnostic']}")
    st.subheader("Sélections")
    picks = pd.DataFrame(res.get("picks") or [])
    if not picks.empty:
        st.dataframe(picks, hide_index=True, use_container_width=True)
    if res.get("coverage"):
        st.subheader("Couverture de l'univers historique (biais du survivant)")
        st.dataframe(pd.DataFrame(res["coverage"]), hide_index=True)
    for w in res.get("warnings", []):
        st.caption("⚠ " + w)


def _ctx_like():
    from scanner.pipeline import make_context
    return make_context(C)


def page_history():
    from scanner.historical import FEATURES, similarity, study
    st.header("Gagnants historiques vs échecs")
    st.caption("Caractéristiques au moment de l'étude (point-in-time), comparées entre grands gagnants et sociétés "
               "prometteuses qui ont échoué. La liste des gagnants est choisie a posteriori : seul le backtest valide la méthode.")
    if st.button("Lancer l'étude", type="primary") or "study" in st.session_state:
        if "study" not in st.session_state:
            with st.spinner("Calcul…"):
                st.session_state["study"] = study(_ctx_like())
        stv = st.session_state["study"]
        rows = pd.DataFrame(stv["rows"])
        if rows.empty:
            st.warning("Données insuffisantes.")
            return
        st.dataframe(rows, hide_index=True, use_container_width=True)
        st.subheader("Profil médian")
        st.dataframe(pd.DataFrame(stv["profile"]), use_container_width=True)
        if not df.empty:
            cur = pd.DataFrame([{"ticker": t, **{k: (store.score_details(t, run_id) or {}).get("features", {}).get(k) for k in FEATURES}}
                                for t in df.sort_values("global_score", ascending=False).head(400)["ticker"]])
            sim = similarity(cur, stv)
            if not sim.empty:
                st.subheader("Sociétés actuelles les plus proches des gagnants (et éloignées des échecs)")
                sim = sim.merge(df[["ticker", "name", "global_score", "profiles"]], on="ticker", how="left")
                st.dataframe(sim.head(30), hide_index=True, use_container_width=True)


def page_settings():
    st.header("Paramètres")
    st.caption(f"Fichier : {C['_path']} — vos modifications sont enregistrées dans config.local.yaml (prioritaire).")
    d = C["detection"]
    with st.form("settings"):
        c = st.columns(3)
        min_cap = c[0].number_input("Capitalisation minimale de l'univers ($)", value=float(C["universe"]["min_market_cap"]), step=1e8, format="%.0f")
        min_score = c[1].number_input("Score minimal d'opportunité", value=float(d["min_global_score"]))
        max_risk = c[2].number_input("Risque maximal", value=float(d["max_risk_score"]))
        st.markdown("**Pondérations du score global**")
        wcols = st.columns(len(C["scoring"]["weights"]))
        weights = {k: wcols[i].number_input(SCORE_LABELS.get(k, k), value=float(v), key=f"w_{k}")
                   for i, (k, v) in enumerate(C["scoring"]["weights"].items())}
        conv_pts = st.number_input("Points par niveau de conviction", value=float(C["scoring"].get("conviction_points_per_level", 4)))
        if st.form_submit_button("Enregistrer"):
            ov = {"universe": {"min_market_cap": min_cap},
                  "detection": {"min_global_score": min_score, "max_risk_score": max_risk},
                  "scoring": {"weights": weights, "conviction_points_per_level": conv_pts}}
            save_local_overrides(ov)
            st.success("Enregistré. Cliquez sur « ↻ Ré-analyser » pour appliquer.")
    st.markdown("Les seuils des profils, thèmes, scénarios et alertes se règlent dans `config/config.yaml` (commentés).")
    st.subheader("Historique des analyses")
    st.dataframe(runs, hide_index=True, use_container_width=True)
    logp = resolve_path(C["general"]["log_path"])
    if logp.exists():
        with st.expander("Journal (dernières lignes)"):
            st.code("".join(open(logp, encoding="utf-8", errors="ignore").readlines()[-80:]))



# ======================================================================= TRADING CFD
@st.cache_data(ttl=900, show_spinner=False)
def _candles(ticker, tf):
    from scanner import trading as T
    return T.load_candles(ticker, tf)


@st.cache_data(ttl=3600, show_spinner=False)
def _fx(a, b):
    from scanner import trading as T
    return T.fx_rate(a, b)


@st.cache_data(ttl=3600, show_spinner=False)
def _bt(ticker, tf, kind, stop_atr, rr, max_bars, spread, frais, since):
    from scanner import trading as T
    r = T.backtest_signal(_candles(ticker, tf), kind, stop_atr, rr, max_bars, spread, frais_annuels=frais, since=since)
    return {k: v for k, v in r.items()}


def page_trading():
    from scanner import trading as T
    st.header("Trading CFD : aide à la décision")
    st.error("⚠️ La grande majorité des comptes particuliers perdent de l'argent avec les CFD. Ne mise que ce que tu "
             "acceptes de perdre entièrement. Les signaux ci-dessous sont testés sur l'historique : un signal sans "
             "avantage mesuré n'en a pas, même s'il paraît convaincant sur un graphique.")
    c = st.columns(3)
    inst = c[0].selectbox("Instrument", list(T.INSTRUMENTS), key="tr_inst")
    tf = c[1].selectbox("Bougies", ["1d", "4h"], format_func=lambda x: {"1d": "1 jour", "4h": "4 heures"}[x], key="tr_tf")
    compte = c[2].selectbox("Devise du compte", ["GBP", "EUR", "USD"], key="tr_cur")
    meta = T.INSTRUMENTS[inst]
    with st.spinner("Chargement des cours…"):
        df = _candles(meta["ticker"], tf)
    if df.empty:
        st.warning("Cours indisponibles pour le moment.")
        return
    d = T.indicators(df)
    piv = T.zigzag(d)
    last = d.iloc[-1]
    tabs = st.tabs(["📈 Graphique & signaux", "🧮 Calculateur de position", "🧪 Les signaux marchent-ils ?", "📒 Journal"])

    # ------------------------------------------------------------- graphique
    with tabs[0]:
        n_show = st.slider("Bougies affichées", 60, 600, 200, step=20)
        v = d.iloc[-n_show:]
        from plotly.subplots import make_subplots
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25], vertical_spacing=0.03)
        fig.add_trace(go.Candlestick(x=v.index, open=v.open, high=v.high, low=v.low, close=v.close, name="Cours"), 1, 1)
        fig.add_trace(go.Scatter(x=v.index, y=v.sma50, name="Moyenne 50", line=dict(width=1)), 1, 1)
        fig.add_trace(go.Scatter(x=v.index, y=v.sma200, name="Moyenne 200", line=dict(width=1)), 1, 1)
        pv = [p for p in piv if p["date"] >= v.index[0]]
        if pv:
            fig.add_trace(go.Scatter(x=[p["date"] for p in pv], y=[p["prix"] for p in pv], mode="lines+markers",
                                     name="Hauts / bas (zigzag)", line=dict(dash="dot", color="#888")), 1, 1)
        imp = T.elliott_impulse(piv)
        if imp and imp["pivots"][0]["date"] >= v.index[0]:
            for k_, p in enumerate(imp["pivots"]):
                fig.add_annotation(x=p["date"], y=p["prix"], text=str(k_) if k_ else "début", showarrow=True, row=1, col=1)
        sr = T.support_resistance(piv, last.close)
        for y in sr["supports"]:
            fig.add_hline(y=y, line=dict(color="green", width=1, dash="dash"), row=1, col=1)
        for y in sr["resistances"]:
            fig.add_hline(y=y, line=dict(color="red", width=1, dash="dash"), row=1, col=1)
        fig.add_trace(go.Scatter(x=v.index, y=v.rsi, name="RSI", line=dict(width=1)), 2, 1)
        fig.add_hline(y=70, line=dict(dash="dot", color="red"), row=2, col=1)
        fig.add_hline(y=30, line=dict(dash="dot", color="green"), row=2, col=1)
        fig.update_layout(height=650, xaxis_rangeslider_visible=False, margin=dict(t=20))
        st.plotly_chart(fig, use_container_width=True)
        cc = st.columns(4)
        cc[0].metric("Dernier cours", f"{last.close:,.2f}")
        cc[1].metric("Tendance", "Haussière" if last.close > last.sma200 else "Baissière",
                     help="Cours au-dessus ou en dessous de la moyenne des 200 dernières bougies")
        cc[2].metric("RSI", f"{last.rsi:.0f}", help="Au-dessus de 70 : beaucoup monté récemment ; sous 30 : beaucoup baissé")
        cc[3].metric("ATR (amplitude moyenne)", f"{last.atr:,.2f}", help="Mouvement moyen d'une bougie : sert à placer le stop")
        st.markdown(f"**Supports** (planchers, en vert) : {', '.join(f'{x:,.1f}' for x in sr['supports']) or '—'} · "
                    f"**Résistances** (plafonds, en rouge) : {', '.join(f'{x:,.1f}' for x in sr['resistances']) or '—'}")
        st.subheader("Signaux du moment")
        i = len(d) - 1
        rng = np.random.default_rng(0)
        any_sig = False
        for kind in ("elliott", "tendance", "rsi"):
            sgn = T.signal_at(d, i, kind, piv, rng)
            if kind == "elliott" and imp:
                st.info(f"Vagues d'Elliott : une impulsion **{imp['sens']}** en 5 vagues est visible "
                        f"(numérotée 1 à 5 sur le graphique). Lecture classique : {imp['attendu']} attendue.")
                sgn = -1 if imp["sens"] == "haussière" else 1
            if sgn:
                any_sig = True
                plan = T.suggest_plan(d, sgn)
                st.markdown(f"- **{kind}** → {plan['sens']} · entrée ≈ {plan['entree']:,.2f} · stop {plan['stop']:,.2f} · "
                            f"objectif {plan['objectif']:,.2f}")
                if st.button(f"Envoyer ce plan au calculateur ({kind})", key=f"plan_{kind}"):
                    st.session_state.update(tr_entry=float(plan["entree"]), tr_stop=float(plan["stop"]),
                                            tr_target=float(plan["objectif"]))
                    st.success("Plan envoyé : ouvre l'onglet « Calculateur de position ».")
        if not any_sig:
            st.caption("Aucun signal à la dernière bougie. Pas de signal = pas de pari : c'est une décision aussi.")
        st.caption("Avant de suivre un signal, regarde son résultat historique dans l'onglet « Les signaux marchent-ils ? ».")

    # ------------------------------------------------------------- calculateur
    with tabs[1]:
        fx = _fx(meta["devise"], compte)
        c = st.columns(3)
        capital = c[0].number_input(f"Capital du compte ({compte})", 10.0, 1e7, 100.0, step=10.0)
        risque = c[1].number_input(f"Perte maximale si le stop est touché ({compte})", 0.5, 1e6, 5.0, step=0.5)
        levier_max = c[2].number_input("Levier maximum autorisé (indices UK : 20)", 1.0, 100.0, 20.0)
        c = st.columns(3)
        entree = c[0].number_input("Prix d'entrée", value=float(st.session_state.get("tr_entry", round(last.close, 2))), format="%.4f")
        stop = c[1].number_input("Stop (prix où tu admets avoir tort)",
                                 value=float(st.session_state.get("tr_stop", round(last.close - 1.5 * last.atr, 2))), format="%.4f")
        objectif = c[2].number_input("Objectif (prix où tu encaisses)",
                                     value=float(st.session_state.get("tr_target", round(last.close + 3 * last.atr, 2))), format="%.4f")
        frais = st.slider("Frais de nuit annuels du CFD (%)", 0.0, 12.0, 6.5, 0.5,
                          help="Ordre de grandeur pour un CFD sur indice : taux d'intérêt + marge du courtier. Vérifie dans Trading 212.") / 100
        sens = "Acheter" if stop < entree else "Vendre"
        try:
            sz = T.position_size(capital, risque, entree, stop, objectif, fx, levier_max, frais, meta["spread"])
        except ValueError as exc:
            st.error(str(exc))
            return
        bad_target = (sens == "Acheter" and objectif <= entree) or (sens == "Vendre" and objectif >= entree)
        st.markdown(f"### Ordre : **{sens}** {sz.quantite:,.3f} unités de {inst}")
        m = st.columns(4)
        m[0].metric("Valeur de la position", f"{sz.exposition:,.0f} {compte}")
        m[1].metric("Marge bloquée", f"{sz.marge:,.0f} {compte}")
        m[2].metric("Levier effectif", f"{sz.levier_effectif:.1f}x")
        m[3].metric("Distance au stop", f"{sz.distance_stop_pct * 100:.2f} %")
        m = st.columns(4)
        m[0].metric("Si le stop est touché", f"−{sz.perte_si_stop:,.2f} {compte}")
        m[1].metric("Si l'objectif est atteint", f"+{sz.gain_si_objectif:,.2f} {compte}")
        m[2].metric("Gain / risque", f"{sz.ratio:.1f}", help="Vise au moins 2 : gagner 2 fois ce que tu risques")
        m[3].metric("Frais par nuit", f"{sz.frais_nuit:,.2f} {compte}")
        st.caption(f"Coût de l'écart achat-vente ≈ {sz.cout_ecart:,.2f} {compte} · Taux de change utilisé : 1 {meta['devise']} = {fx:.4f} {compte}")
        if bad_target:
            st.error("L'objectif est du mauvais côté de l'entrée.")
        if sz.ratio < 2 and not bad_target:
            st.warning("Le gain visé est inférieur à 2 fois le risque : il faut alors gagner plus d'un pari sur trois pour être rentable.")
        if sz.marge > capital:
            st.error("La marge demandée dépasse ton capital : stop trop proche ou position trop grosse. Éloigne le stop ou réduis le risque.")
        if risque > capital * 0.05:
            st.warning(f"Tu risques {risque / capital * 100:.0f} % du compte sur ce pari. Une règle prudente est 1 à 5 % maximum.")
        st.info(f"Avec {risque:.2f} {compte} de risque par pari, il faut **{int(capital // risque)} pertes d'affilée** pour vider le compte. "
                f"Dans les tests historiques, des séries de 6 à 13 pertes d'affilée sont arrivées.")
        st.markdown("**Dans Trading 212** : saisis la quantité ci-dessus, puis renseigne **Stop loss** = "
                    f"{stop:,.2f} et **Take profit** = {objectif:,.2f}. La position se fermera toute seule.")
        with st.expander("Noter ce pari dans le journal"):
            setup = st.selectbox("Raison du pari", ["elliott", "tendance", "rsi", "support/résistance", "autre"])
            notes = st.text_input("Notes")
            if st.button("Enregistrer dans le journal"):
                T.journal_add(store, ouvert_le=str(pd.Timestamp.today().date()), instrument=inst, sens=sens, setup=setup,
                              entree=entree, stop=stop, objectif=objectif, quantite=sz.quantite, risque=risque,
                              devise=compte, notes=notes)
                st.success("Pari enregistré.")

    # ------------------------------------------------------------- backtest
    with tabs[2]:
        st.markdown("Chaque signal est rejoué sur l'historique avec les mêmes règles : entrée à la bougie suivante, "
                    "stop à 1,5 ATR, objectif à 2 fois le risque, sortie forcée après 30 bougies. Écart achat-vente "
                    "et **frais de nuit déduits**. Résultat en **R** : +2 R = objectif atteint, −1 R = stop touché.")
        c = st.columns(4)
        stop_atr = c[0].number_input("Stop (× ATR)", 0.5, 5.0, 1.5, 0.25)
        rr = c[1].number_input("Objectif (× risque)", 0.5, 5.0, 2.0, 0.5)
        max_bars = c[2].number_input("Durée max (bougies)", 5, 200, 30, 5)
        since = c[3].text_input("Depuis (AAAA-MM-JJ)", "2000-01-01" if tf == "1d" else "")
        frais_bt = st.slider("Frais de nuit annuels (%)", 0.0, 12.0, 6.5, 0.5, key="bt_frais") / 100
        rows, curves = [], {}
        with st.spinner("Test en cours…"):
            for kind, desc in T.SIGNALS.items():
                r = _bt(meta["ticker"], tf, kind, stop_atr, rr, int(max_bars), meta["spread"], frais_bt, since or None)
                if r["n"]:
                    rows.append({"Signal": kind, "Description": desc, "Paris": r["n"], "Réussite": f"{r['taux_reussite'] * 100:.0f} %",
                                 "Gain moyen par pari": f"{r['esperance_R']:+.2f} R", "Fiabilité (t)": f"{r['t_stat']:.1f}",
                                 "Pire série de pertes": r["pire_serie_pertes"], "Total": f"{r['total_R']:+.0f} R"})
                    curves[kind] = r["trades"].set_index("date")["R"].cumsum()
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        if curves:
            st.plotly_chart(px.line(pd.DataFrame(curves).ffill(), title="Gains cumulés en R (1 R = ta perte maximale par pari)"),
                            use_container_width=True)
        st.markdown("**Comment lire** :")
        st.markdown("- **Gain moyen par pari** : au-dessus de 0, le signal a gagné de l'argent en moyenne. "
                    "Avec 5 £ par pari, +0,20 R = +1 £ par pari en moyenne.\n"
                    "- **Fiabilité (t)** : sous 2, le résultat peut être dû au hasard. Au-dessus de 3, c'est sérieux.\n"
                    "- Compare toujours à la ligne **hasard** : un signal qui ne fait pas mieux que le hasard n'apporte rien.")

    # ------------------------------------------------------------- journal
    with tabs[3]:
        jd = T.journal_df(store)
        if jd.empty:
            st.info("Aucun pari noté. Enregistre-les depuis le calculateur.")
            return
        open_ = jd[jd["sortie"].isna()]
        if not open_.empty:
            st.subheader("Paris en cours")
            st.dataframe(open_[["id", "ouvert_le", "instrument", "sens", "setup", "entree", "stop", "objectif", "quantite", "risque"]],
                         hide_index=True, use_container_width=True)
            c = st.columns(3)
            tid = c[0].selectbox("Pari à clôturer", open_["id"].tolist())
            sortie = c[1].number_input("Prix de sortie", value=0.0, format="%.4f")
            if c[2].button("Clôturer") and sortie > 0:
                row = open_.set_index("id").loc[tid]
                inst_meta = T.INSTRUMENTS.get(row["instrument"], {"devise": row["devise"]})
                T.journal_close(store, int(tid), sortie, str(pd.Timestamp.today().date()), _fx(inst_meta["devise"], row["devise"]))
                st.rerun()
        closed = jd[jd["sortie"].notna()].sort_values("id")
        if not closed.empty:
            s = T.summarize(closed, "R")
            st.subheader("Tes résultats")
            c = st.columns(5)
            c[0].metric("Paris clôturés", s["n"])
            c[1].metric("Réussite", f"{s['taux_reussite'] * 100:.0f} %")
            c[2].metric("Gain moyen", f"{s['esperance_R']:+.2f} R")
            c[3].metric("Résultat total", f"{closed['resultat'].sum():+,.2f} {closed['devise'].iloc[-1]}")
            c[4].metric("Pire série de pertes", s["pire_serie_pertes"])
            if s["n"] < 20:
                st.info(f"Encore {20 - s['n']} paris avant de pouvoir juger ta méthode : en dessous de 20, tout peut être de la chance.")
            elif s["t_stat"] > 2:
                st.success(f"Après {s['n']} paris, tes gains semblent réels (fiabilité t = {s['t_stat']:.1f}). Continue à noter pour confirmer.")
            else:
                st.warning(f"Après {s['n']} paris, rien ne montre encore un avantage (fiabilité t = {s['t_stat']:.1f}). "
                           "Le résultat peut être de la chance, dans un sens comme dans l'autre.")
            st.plotly_chart(px.line(closed.assign(cumul=closed["resultat"].cumsum()), x="ferme_le", y="cumul",
                                    title="Résultat cumulé", markers=True), use_container_width=True)
            st.dataframe(s["trades"].groupby("setup")["R"].agg(["count", "mean"]).rename(columns={"count": "paris", "mean": "R moyen"}),
                         use_container_width=True)
        st.dataframe(jd, hide_index=True, use_container_width=True)

{"Tableau de bord": page_dashboard, "Opportunités": page_opportunities, "Fiche entreprise": page_company,
 "Watchlist": page_watchlist, "Alertes": page_alerts, "Backtest": page_backtest,
 "Gagnants historiques": page_history, "Trading CFD": page_trading, "Paramètres": page_settings}[page]()
