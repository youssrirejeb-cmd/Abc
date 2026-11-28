"""Module 2 : nettoyage et normalisation des données.

* Faits comptables : conversion en tableaux numpy, durée des périodes,
  suppression des valeurs aberrantes ou invalides, conversion en USD.
* Prix : suppression des cours nuls/négatifs, des doublons, des sauts
  manifestement erronés (erreurs de données Yahoo).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

log = logging.getLogger("scanner.cleaning")

NAT = np.datetime64("NaT", "D")

# Concepts qui ne peuvent pas être négatifs
NON_NEGATIVE = {"revenue", "cost_of_revenue", "rnd", "cash", "short_investments", "lt_debt_total",
                "lt_debt_noncurrent", "lt_debt_current", "st_debt", "assets", "liabilities",
                "current_assets", "current_liabilities", "goodwill", "shares_out", "shares_diluted",
                "capex", "dna", "sbc", "dividends_paid", "buybacks", "interest_expense"}


@dataclass
class FactArray:
    start: np.ndarray   # datetime64[D] (NaT pour les valeurs instantanées)
    end: np.ndarray     # datetime64[D]
    filed: np.ndarray   # datetime64[D]
    val: np.ndarray     # float64 (USD pour les montants)
    prio: np.ndarray    # int (priorité du concept source, 0 = meilleur)
    dur: np.ndarray     # durée en jours (0 pour instantané)
    annual_form: np.ndarray  # bool

    def __len__(self) -> int:
        return len(self.val)


def _to_d(x) -> np.datetime64:
    if not x:
        return NAT
    try:
        return np.datetime64(str(x)[:10], "D")
    except ValueError:
        return NAT


def build_fact_arrays(payload: dict, fx=None) -> dict[str, FactArray]:
    """Transforme le format compact en tableaux nettoyés, convertis en USD."""
    from .collect.sec import ANNUAL_FORMS, INSTANT_CONCEPTS, SHARE_CONCEPTS

    out: dict[str, FactArray] = {}
    for std, rows in (payload.get("facts") or {}).items():
        if not rows:
            continue
        start, end, filed, val, prio, annual = [], [], [], [], [], []
        fx_cache: dict[tuple[str, str], float | None] = {}
        for r in rows:
            s, e, v, form, f, _fp, unit, p = (list(r) + [None] * 8)[:8]
            if v is None or e is None or f is None:
                continue
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            if not np.isfinite(v):
                continue
            if std in NON_NEGATIVE and v < 0:
                v = abs(v) if std in ("capex", "dividends_paid", "buybacks", "interest_expense") else None
                if v is None:
                    continue
            if std not in SHARE_CONCEPTS and unit and unit != "shares":
                cur = unit.split("/")[0]
                if cur != "USD":
                    if fx is None:
                        continue
                    k = (cur, e)
                    if k not in fx_cache:
                        fx_cache[k] = fx.rate(cur, e)
                    rate = fx_cache[k]
                    if rate is None:
                        continue
                    v *= rate
            ed = _to_d(e)
            fd = _to_d(f)
            if ed is NAT or fd is NAT:
                continue
            start.append(_to_d(s) if std not in INSTANT_CONCEPTS else NAT)
            end.append(ed)
            filed.append(fd)
            val.append(v)
            prio.append(int(p or 0))
            annual.append(form in ANNUAL_FORMS)
        if not val:
            continue
        st = np.array(start, dtype="datetime64[D]")
        en = np.array(end, dtype="datetime64[D]")
        dur = np.where(np.isnat(st), 0, (en - st).astype("timedelta64[D]").astype(np.int64))
        fa = FactArray(st, en, np.array(filed, dtype="datetime64[D]"), np.array(val, dtype=np.float64),
                       np.array(prio, dtype=np.int64), dur, np.array(annual, dtype=bool))
        # Retire les doublons exacts (même période, même valeur, même dépôt)
        key = pd.DataFrame({"s": fa.start, "e": fa.end, "f": fa.filed, "v": fa.val, "p": fa.prio})
        keep = ~key.duplicated().to_numpy()
        out[std] = FactArray(*(arr[keep] for arr in (fa.start, fa.end, fa.filed, fa.val, fa.prio, fa.dur,
                                                      fa.annual_form)))
    return out


def clean_prices(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """Nettoie une série de prix : NaN, doublons, pics aberrants isolés."""
    if df is None or df.empty:
        return None
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df[(df["close"] > 0) & df["close"].notna()]
    if len(df) < 3:
        return None
    c = df["close"].to_numpy()
    # Pic isolé (x5 puis retour) = erreur de cotation typique
    prev, nxt = np.roll(c, 1), np.roll(c, -1)
    ratio_prev, ratio_next = c / prev, c / nxt
    spikes = ((ratio_prev > 5) & (ratio_next > 5)) | ((ratio_prev < 0.2) & (ratio_next < 0.2))
    spikes[0] = spikes[-1] = False
    if spikes.any():
        df = df[~spikes]
    adj = df["adj_close"].where(df["adj_close"] > 0)
    df = df.assign(adj_close=adj.fillna(df["close"]))
    return df
