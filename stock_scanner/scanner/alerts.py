"""Module 9 : alertes.

Comparaison du dernier run avec le précédent :
  * nouvelle opportunité détectée,
  * variation importante du score,
  * nouveau profil (ex. passage en « Retournement »),
  * watchlist : cours sous l'objectif, seuils de baisse, seuils de score.
Envoi optionnel par e-mail (SMTP) et/ou webhook (ntfy, Discord, Slack...).
"""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

import requests

from .detection import PROFILE_LABELS
from .storage import Storage, now_iso

log = logging.getLogger("scanner.alerts")


def generate_alerts(store: Storage, cfg: dict, run_id: int) -> list[dict]:
    acfg = cfg["alerts"]
    cur = store.scores_df(run_id)
    if cur.empty:
        return []
    prev_id = store.previous_run_id(run_id)
    prev = store.scores_df(prev_id) if prev_id else cur.iloc[0:0]
    prev = prev.set_index("ticker") if not prev.empty else prev
    alerts: list[dict] = []

    def add(t, kind, msg):
        alerts.append({"ticker": t, "kind": kind, "message": msg})

    for _, r in cur.iterrows():
        t = r["ticker"]
        p = prev.loc[t] if (not prev.empty and t in prev.index) else None
        # nouvelle opportunité : seulement pour une société déjà analysée au run précédent
        # (une société qui entre dans l'univers n'est pas un « changement »)
        if acfg.get("new_opportunity", True) and r["is_opportunity"] and p is not None and not p["is_opportunity"]:
            if prev_id:
                add(t, "nouvelle_opportunite", f"{t} ({r['name']}) devient une opportunité : score {r['global_score']:.0f}, "
                                               f"profils {r['profiles'] or '-'}.")
        if p is not None and p["global_score"] is not None and r["global_score"] is not None:
            d = r["global_score"] - p["global_score"]
            if abs(d) >= acfg.get("score_change_threshold", 10):
                add(t, "variation_score", f"{t} : score {p['global_score']:.0f} → {r['global_score']:.0f} ({d:+.0f}).")
            new_prof = set((r["profiles"] or "").split(",")) - set((p["profiles"] or "").split(",")) - {""}
            for code in sorted(new_prof):
                add(t, "nouveau_profil", f"{t} entre dans le profil {PROFILE_LABELS.get(code, code)}.")

    wl = store.query_df("SELECT * FROM watchlist")
    cur_i = cur.set_index("ticker")
    for _, w in wl.iterrows():
        t = w["ticker"]
        if t not in cur_i.index:
            continue
        r = cur_i.loc[t]
        if w["target_price"] and r["price"] and r["price"] <= w["target_price"]:
            add(t, "watchlist_prix", f"{t} est sous votre prix cible ({r['price']:.2f} ≤ {w['target_price']:.2f}).")
        if w["alert_score_above"] and r["global_score"] >= w["alert_score_above"]:
            add(t, "watchlist_score", f"{t} : score {r['global_score']:.0f} ≥ seuil {w['alert_score_above']:.0f}.")
        if w["alert_score_below"] and r["global_score"] <= w["alert_score_below"]:
            add(t, "watchlist_score", f"{t} : score {r['global_score']:.0f} ≤ seuil {w['alert_score_below']:.0f}.")
        p = prev.loc[t] if (not prev.empty and t in prev.index) else None
        for lv in acfg.get("watchlist_drawdown_levels", []):
            if r["drawdown"] is not None and r["drawdown"] >= lv and (p is None or (p["drawdown"] or 0) < lv):
                add(t, "watchlist_baisse", f"{t} (watchlist) a franchi une baisse de {lv * 100:.0f} % depuis son plus haut.")
    if alerts:
        ts = now_iso()
        store.executemany("INSERT INTO alerts(created_at, run_id, ticker, kind, message) VALUES(?,?,?,?,?)",
                          [(ts, run_id, a["ticker"], a["kind"], a["message"]) for a in alerts])
    log.info("%d alertes générées", len(alerts))
    return alerts


def dispatch_alerts(store: Storage, cfg: dict, alerts: list[dict]) -> dict:
    """Envoie les alertes par e-mail / webhook si configurés."""
    res = {"email": False, "webhook": False}
    if not alerts:
        return res
    body = "\n".join(f"• {a['message']}" for a in alerts[:100])
    subject = f"Scanner : {len(alerts)} alerte(s)"
    ecfg = cfg["alerts"].get("email", {})
    if ecfg.get("enabled") and ecfg.get("to"):
        try:
            send_email(ecfg, subject, body)
            res["email"] = True
        except Exception as exc:  # noqa: BLE001
            log.warning("Envoi e-mail impossible : %s", exc)
    wcfg = cfg["alerts"].get("webhook", {})
    if wcfg.get("enabled") and wcfg.get("url"):
        try:
            send_webhook(wcfg["url"], subject, body)
            res["webhook"] = True
        except Exception as exc:  # noqa: BLE001
            log.warning("Webhook impossible : %s", exc)
    if res["email"] or res["webhook"]:
        store.execute("UPDATE alerts SET sent=1 WHERE sent=0")
    return res


def send_email(ecfg: dict, subject: str, body: str, smtp_cls=smtplib.SMTP) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = ecfg.get("username") or ecfg["to"]
    msg["To"] = ecfg["to"]
    msg.set_content(body)
    with smtp_cls(ecfg["smtp_host"], int(ecfg.get("smtp_port", 587)), timeout=30) as s:
        if int(ecfg.get("smtp_port", 587)) == 587:
            s.starttls()
        pwd = os.environ.get(ecfg.get("password_env", "SCANNER_SMTP_PASSWORD"))
        if ecfg.get("username") and pwd:
            s.login(ecfg["username"], pwd)
        s.send_message(msg)


def send_webhook(url: str, subject: str, body: str) -> None:
    if "discord.com" in url:
        payload, kw = {"content": f"**{subject}**\n{body}"[:1900]}, "json"
    elif "hooks.slack.com" in url:
        payload, kw = {"text": f"*{subject}*\n{body}"}, "json"
    else:  # ntfy.sh et webhooks génériques : texte brut
        r = requests.post(url, data=body.encode("utf-8"), headers={"Title": subject.encode("utf-8")}, timeout=20)
        r.raise_for_status()
        return
    r = requests.post(url, **{kw: payload}, timeout=20)
    r.raise_for_status()
