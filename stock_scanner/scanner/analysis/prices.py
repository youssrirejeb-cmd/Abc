"""Indicateurs boursiers point-in-time (cours, plus haut historique, drawdown,
performances, volatilité)."""
from __future__ import annotations

import numpy as np
import pandas as pd


class PriceSeries:
    def __init__(self, df: pd.DataFrame):
        self.dates = df.index.values.astype("datetime64[D]")
        self.close = df["close"].to_numpy(dtype=float)        # ajusté des splits
        self.adj = df["adj_close"].to_numpy(dtype=float)      # rendement total
        split = df["split"].to_numpy(dtype=float)
        s = np.where(split > 0, split, 1.0)
        rev_cum = np.cumprod(s[::-1])[::-1]
        factor = np.append(rev_cum[1:], 1.0)                  # produit des splits postérieurs
        self.split_factor_after = factor
        self.unadj = self.close * factor                       # cours réellement coté
        self.dividend = df["dividend"].to_numpy(dtype=float)
        self.split = split

    def __len__(self):
        return len(self.dates)

    @property
    def first_date(self):
        return self.dates[0] if len(self.dates) else None

    @property
    def last_date(self):
        return self.dates[-1] if len(self.dates) else None

    def idx(self, as_of) -> int:
        """Indice du dernier cours <= as_of (-1 si aucun)."""
        return int(np.searchsorted(self.dates, np.datetime64(as_of, "D"), side="right")) - 1

    def splits_between(self, d0, d1) -> float:
        """Produit des splits entre d0 (exclu) et d1 (inclus)."""
        i0, i1 = self.idx(d0), self.idx(d1)
        if i0 < 0 or i1 < 0:
            return 1.0
        return float(self.split_factor_after[i0] / self.split_factor_after[i1])

    def features(self, as_of) -> dict:
        i = self.idx(as_of)
        if i < 0:
            return {}
        as_of = np.datetime64(as_of, "D")
        # cours trop ancien (radiation, suspension) : pas de données exploitables
        if (as_of - self.dates[i]).astype(int) > 10:
            return {"stale_price": True, "last_price_date": str(self.dates[i])}
        c = self.close[: i + 1]
        a = self.adj[: i + 1]
        d = self.dates[: i + 1]
        out: dict = {"price": float(self.unadj[i]), "price_adj": float(c[-1]), "price_date": str(d[-1])}
        ath_i = int(np.argmax(c))
        out["ath"] = float(c[ath_i])
        out["ath_date"] = str(d[ath_i])
        out["dd_ath"] = float(1 - c[-1] / c[ath_i])
        out["years_since_ath"] = float((d[-1] - d[ath_i]).astype(int) / 365.25)
        out["history_years"] = float((d[-1] - d[0]).astype(int) / 365.25)

        def back(days: int) -> int:
            return int(np.searchsorted(d, d[-1] - np.timedelta64(days, "D"), side="right")) - 1

        j = back(365)
        if j >= 0:
            w = c[j:]
            out["high_52w"] = float(w.max())
            out["dd_52w"] = float(1 - c[-1] / w.max())
        for yrs in (1, 3, 5, 10, 15):
            j = back(int(365.25 * yrs))
            if j >= 0 and (d[-1] - d[0]).astype(int) >= 365 * yrs - 10:
                out[f"ret_{yrs}y"] = float(a[-1] / a[j] - 1)
        j = back(365)
        if j >= 0 and i - j > 100:
            r = np.diff(np.log(a[j:]))
            out["vol_1y"] = float(np.nanstd(r) * np.sqrt(252))
        j = back(int(365.25 * 5))
        if j >= 0:
            w = a[j:]
            peak = np.maximum.accumulate(w)
            out["max_dd_5y"] = float(np.max(1 - w / peak))
        # performance du cours de 1 an : « résultats s'améliorent avant le cours »
        return out

    def series(self, start=None) -> pd.DataFrame:
        df = pd.DataFrame({"close": self.close, "adj_close": self.adj, "price": self.unadj},
                          index=pd.to_datetime(self.dates))
        return df if start is None else df[df.index >= pd.Timestamp(start)]
