"""Moteur « point-in-time » : que savait-on des comptes à une date donnée ?

Toutes les fonctions acceptent une date `as_of` et n'utilisent que les faits
déposés (filed) au plus tard à cette date. C'est la même logique qui sert
au scanner en direct et au backtesting : aucune information future.
"""
from __future__ import annotations

import numpy as np

from ..cleaning import FactArray

DAY = np.timedelta64(1, "D")
MAX_STALENESS_DAYS = 550  # au-delà, la société ne publie plus : donnée considérée absente

# Pour ces concepts on garde, pour une période donnée, la valeur maximale entre
# concepts XBRL concurrents (le total est toujours >= ses composantes).
MAX_STRATEGY = {"revenue"}


def _d(x) -> np.datetime64:
    return np.datetime64(str(x)[:10], "D")


class Fundamentals:
    def __init__(self, arrays: dict[str, FactArray], lag_days: int = 0):
        self.a = arrays
        self.lag = np.timedelta64(int(lag_days), "D")
        self._cache: dict = {}

    def has(self, concept: str) -> bool:
        return concept in self.a and len(self.a[concept]) > 0

    # ------------------------------------------------------------ sélection
    def _select(self, concept: str, as_of: np.datetime64, mask_fn) -> dict[tuple, float]:
        """Retourne {(start, end): valeur} pour les faits connus à as_of, en
        appliquant la stratégie de fusion des concepts."""
        fa = self.a.get(concept)
        if fa is None:
            return {}
        m = (fa.filed + self.lag <= as_of) & mask_fn(fa)
        if not m.any():
            return {}
        idx = np.nonzero(m)[0]
        best: dict[tuple, tuple] = {}
        use_max = concept in MAX_STRATEGY
        for i in idx:
            k = (fa.start[i], fa.end[i])
            cand = (fa.prio[i], fa.filed[i], fa.val[i])
            cur = best.get(k)
            if cur is None:
                best[k] = cand
            elif use_max:
                # même période : max entre concepts, mais la plus récente pour un même concept
                if cand[0] == cur[0]:
                    if cand[1] >= cur[1]:
                        best[k] = cand
                elif cand[2] > cur[2]:
                    best[k] = cand
            else:
                if cand[0] < cur[0] or (cand[0] == cur[0] and cand[1] >= cur[1]):
                    best[k] = cand
        return {k: v[2] for k, v in best.items()}

    def annual(self, concept: str, as_of) -> list[tuple[np.datetime64, float]]:
        """Série des exercices annuels connus à as_of : [(fin, valeur)] triée."""
        as_of = _d(as_of) if not isinstance(as_of, np.datetime64) else as_of
        ck = ("annual", concept, as_of)
        if ck in self._cache:
            return self._cache[ck]
        sel = self._select(concept, as_of, lambda fa: (fa.dur >= 330) & (fa.dur <= 400))
        by_end: dict[np.datetime64, float] = {}
        for (s, e), v in sel.items():
            # deux exercices très proches = même exercice (dates de fin décalées de qq jours)
            by_end[e] = v
        ends = sorted(by_end)
        merged: list[tuple[np.datetime64, float]] = []
        for e in ends:
            if merged and (e - merged[-1][0]) < np.timedelta64(300, "D"):
                merged[-1] = (e, by_end[e])
            else:
                merged.append((e, by_end[e]))
        self._cache[ck] = merged
        return merged

    def ttm(self, concept: str, as_of) -> tuple[float | None, np.datetime64 | None]:
        """Valeur sur 12 mois glissants connue à as_of, et date de fin de période.

        TTM = dernier exercice annuel + cumul depuis le début de l'exercice en
        cours - cumul de la même période de l'exercice précédent.
        """
        as_of = _d(as_of) if not isinstance(as_of, np.datetime64) else as_of
        ck = ("ttm", concept, as_of)
        if ck in self._cache:
            return self._cache[ck]
        ann = self.annual(concept, as_of)
        if not ann:
            self._cache[ck] = (None, None)
            return None, None
        a_end, a_val = ann[-1]
        result = (a_val, a_end)
        sel = self._select(concept, as_of, lambda fa: (fa.dur >= 75) & (fa.dur <= 300) & (fa.end > a_end))
        if sel:
            # YTD = période qui commence juste après la fin d'exercice
            ytd = [(e, s, v) for (s, e), v in sel.items()
                   if not np.isnat(s) and abs((s - a_end).astype(np.int64)) <= 12]
            if ytd:
                e, s, v = max(ytd, key=lambda x: x[0])
                dur = (e - s).astype(np.int64)
                prior_e = e - np.timedelta64(364, "D")
                prev = self._select(concept, as_of, lambda fa: (fa.dur >= dur - 20) & (fa.dur <= dur + 20)
                                    & (fa.end >= prior_e - 20 * DAY) & (fa.end <= prior_e + 20 * DAY))
                if prev:
                    pv = list(prev.values())[0]
                    result = (a_val + v - pv, e)
        if result[1] is not None and (as_of - result[1]).astype(np.int64) > MAX_STALENESS_DAYS:
            result = (None, None)
        self._cache[ck] = result
        return result

    def instant(self, concept: str, as_of) -> tuple[float | None, np.datetime64 | None]:
        """Dernière valeur de bilan connue à as_of."""
        as_of = _d(as_of) if not isinstance(as_of, np.datetime64) else as_of
        ck = ("inst", concept, as_of)
        if ck in self._cache:
            return self._cache[ck]
        sel = self._select(concept, as_of, lambda fa: fa.end <= as_of)
        if not sel:
            self._cache[ck] = (None, None)
            return None, None
        (s, e), v = max(sel.items(), key=lambda kv: kv[0][1])
        res = (v, e) if (as_of - e).astype(np.int64) <= MAX_STALENESS_DAYS else (None, None)
        self._cache[ck] = res
        return res

    def latest_duration_value(self, concept: str, as_of) -> tuple[float | None, np.datetime64 | None]:
        """Dernière valeur d'un concept de durée sans l'additionner (ex. nombre
        moyen d'actions dilué)."""
        as_of = _d(as_of) if not isinstance(as_of, np.datetime64) else as_of
        sel = self._select(concept, as_of, lambda fa: fa.dur >= 75)
        if not sel:
            return None, None
        (s, e), v = max(sel.items(), key=lambda kv: (kv[0][1], kv[0][1] - kv[0][0]))
        if (as_of - e).astype(np.int64) > MAX_STALENESS_DAYS:
            return None, None
        return v, e

    # ----------------------------------------------------- agrégats usuels
    def shares(self, as_of) -> float | None:
        v, _ = self.instant("shares_out", as_of)
        if v and v > 0:
            return v
        v, _ = self.latest_duration_value("shares_diluted", as_of)
        return v if v and v > 0 else None

    def total_debt(self, as_of) -> float | None:
        tot, _ = self.instant("lt_debt_total", as_of)
        nc, _ = self.instant("lt_debt_noncurrent", as_of)
        cur, _ = self.instant("lt_debt_current", as_of)
        st, _ = self.instant("st_debt", as_of)
        parts_known = any(x is not None for x in (tot, nc, cur, st))
        if not parts_known:
            liab, _ = self.instant("liabilities", as_of)
            return 0.0 if liab is not None else None
        lt = tot if tot is not None else (nc or 0) + (cur or 0)
        return float(lt + (st or 0))

    def cash_total(self, as_of) -> float | None:
        c, _ = self.instant("cash", as_of)
        si, _ = self.instant("short_investments", as_of)
        if c is None and si is None:
            return None
        return float((c or 0) + (si or 0))

    def gross_profit(self, as_of) -> float | None:
        gp, _ = self.ttm("gross_profit", as_of)
        if gp is not None:
            return gp
        rev, _ = self.ttm("revenue", as_of)
        cogs, _ = self.ttm("cost_of_revenue", as_of)
        if rev is not None and cogs is not None and cogs <= rev * 1.2:
            return rev - cogs
        return None

    def fcf(self, as_of) -> float | None:
        ocf, _ = self.ttm("ocf", as_of)
        if ocf is None:
            return None
        capex, _ = self.ttm("capex", as_of)
        return ocf - (capex or 0.0)

    def ebitda(self, as_of) -> float | None:
        op, _ = self.ttm("operating_income", as_of)
        if op is None:
            return None
        dna, _ = self.ttm("dna", as_of)
        return op + (dna or 0.0)

    def annual_table(self, as_of, concepts=("revenue", "gross_profit", "operating_income", "net_income",
                                            "ocf", "capex", "rnd")) -> list[dict]:
        """Tableau annuel (pour l'affichage) : une ligne par exercice."""
        rows: dict[str, dict] = {}
        for c in concepts:
            for e, v in self.annual(c, as_of):
                y = str(e)[:10]
                rows.setdefault(y, {"period_end": y})[c] = v
        # rattache les valeurs proches (fins d'exercice décalées)
        out = sorted(rows.values(), key=lambda r: r["period_end"])
        merged: list[dict] = []
        for r in out:
            if merged and (np.datetime64(r["period_end"]) - np.datetime64(merged[-1]["period_end"])).astype(int) < 300:
                merged[-1].update({k: v for k, v in r.items() if v is not None})
            else:
                merged.append(dict(r))
        for r in merged:
            e = np.datetime64(r["period_end"]) + np.timedelta64(120, "D")
            if r.get("gross_profit") is None:
                cogs = dict((str(k)[:10], v) for k, v in self.annual("cost_of_revenue", e)).get(r["period_end"])
                if cogs is not None and r.get("revenue"):
                    r["gross_profit"] = r["revenue"] - cogs
            if r.get("ocf") is not None:
                r["fcf"] = r["ocf"] - (r.get("capex") or 0)
            sh = self.shares(e)
            r["shares"] = sh
        return merged
