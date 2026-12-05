"""Aide au trading de CFD (indices, actions) : taille de position, analyse de
graphique (points hauts/bas, vagues d'Elliott, supports/résistances, tendance,
RSI, ATR), test historique des signaux et journal des paris.

Avertissement : la grande majorité des comptes particuliers perdent de l'argent
avec les CFD. Les signaux ci-dessous sont testés sur l'historique précisément
pour savoir s'ils ont un avantage ; un signal sans avantage mesuré n'en a pas.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

INSTRUMENTS = {
    "US500 (S&P 500)": {"ticker": "^GSPC", "devise": "USD", "spread": 0.6},
    "US100 (Nasdaq-100)": {"ticker": "^NDX", "devise": "USD", "spread": 1.5},
    "US30 (Dow Jones)": {"ticker": "^DJI", "devise": "USD", "spread": 2.5},
    "UK100 (FTSE 100)": {"ticker": "^FTSE", "devise": "GBP", "spread": 1.0},
    "DE40 (DAX)": {"ticker": "^GDAXI", "devise": "EUR", "spread": 1.2},
    "FRA40 (CAC 40)": {"ticker": "^FCHI", "devise": "EUR", "spread": 1.0},
    "Or (XAU/USD)": {"ticker": "GC=F", "devise": "USD", "spread": 0.4},
    "EUR/USD": {"ticker": "EURUSD=X", "devise": "USD", "spread": 0.00008},
}


# ------------------------------------------------------------------ données
def load_candles(ticker: str, timeframe: str = "1d") -> pd.DataFrame:
    """Bougies OHLC. '1d' = journalier (historique complet), '4h' = 4 heures (2 dernières années)."""
    import yfinance as yf

    if timeframe == "4h":
        raw = yf.download(ticker, period="730d", interval="1h", auto_adjust=False, progress=False)
    else:
        raw = yf.download(ticker, period="max", interval="1d", auto_adjust=False, progress=False)
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    df = raw[["Open", "High", "Low", "Close"]].dropna()
    df.columns = ["open", "high", "low", "close"]
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_convert("UTC").tz_localize(None)
    if timeframe == "4h":
        df = df.resample("4h").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    return df


def fx_rate(from_cur: str, to_cur: str) -> float:
    """Taux de change (1 from_cur = x to_cur)."""
    if from_cur == to_cur:
        return 1.0
    import yfinance as yf

    try:
        s = yf.download(f"{from_cur}{to_cur}=X", period="5d", progress=False)["Close"]
        v = float(s.dropna().iloc[-1].squeeze() if hasattr(s.dropna().iloc[-1], "squeeze") else s.dropna().iloc[-1])
        return v
    except Exception:  # noqa: BLE001
        return {("GBP", "USD"): 1.31, ("USD", "GBP"): 0.76, ("GBP", "EUR"): 1.17, ("EUR", "GBP"): 0.86}.get((from_cur, to_cur), 1.0)


# --------------------------------------------------------------- indicateurs
def indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["sma50"] = d["close"].rolling(50).mean()
    d["sma200"] = d["close"].rolling(200).mean()
    tr = pd.concat([d["high"] - d["low"], (d["high"] - d["close"].shift()).abs(),
                    (d["low"] - d["close"].shift()).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    delta = d["close"].diff()
    up = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    return d


def zigzag(df: pd.DataFrame, atr_mult: float = 3.0) -> list[dict]:
    """Points hauts/bas alternés : un pivot est validé quand le prix repart
    d'au moins `atr_mult` x ATR dans l'autre sens (aucune information future
    au-delà de la confirmation)."""
    d = df if "atr" in df else indicators(df)
    h, l, a = d["high"].to_numpy(), d["low"].to_numpy(), d["atr"].bfill().to_numpy()
    piv: list[dict] = []
    trend = 0
    hi_i, hi_p, lo_i, lo_p = 0, h[0], 0, l[0]
    for i in range(1, len(d)):
        thr = atr_mult * a[i]
        if trend >= 0:
            if h[i] > hi_p:
                hi_i, hi_p = i, h[i]
            if trend == 1 and hi_p - l[i] > thr:  # retournement à la baisse : le haut est confirmé
                piv.append({"i": hi_i, "type": "H", "prix": hi_p, "confirme": i})
                trend, lo_i, lo_p = -1, i, l[i]
                continue
        if trend <= 0:
            if l[i] < lo_p:
                lo_i, lo_p = i, l[i]
            if trend == -1 and h[i] - lo_p > thr:
                piv.append({"i": lo_i, "type": "B", "prix": lo_p, "confirme": i})
                trend, hi_i, hi_p = 1, i, h[i]
                continue
        if trend == 0:
            if hi_p - l[i] > thr:
                piv.append({"i": hi_i, "type": "H", "prix": hi_p, "confirme": i}); trend, lo_i, lo_p = -1, i, l[i]
            elif h[i] - lo_p > thr:
                piv.append({"i": lo_i, "type": "B", "prix": lo_p, "confirme": i}); trend, hi_i, hi_p = 1, i, h[i]
    for p in piv:
        p["date"] = d.index[p["i"]]
    return piv


def elliott_impulse(piv: list[dict]) -> dict | None:
    """Cherche une impulsion en 5 vagues sur les 6 derniers pivots, selon les
    3 règles d'Elliott :
      - la vague 2 ne revient pas sous le départ de la vague 1 ;
      - la vague 3 n'est pas la plus courte des vagues 1, 3, 5 ;
      - la vague 4 ne chevauche pas le sommet de la vague 1.
    Haussière (B-H-B-H-B-H) : on s'attend ensuite à une correction (baisse).
    Baissière (H-B-H-B-H-B) : on s'attend ensuite à un rebond."""
    if len(piv) < 6:
        return None
    p = piv[-6:]
    x = [q["prix"] for q in p]
    types = "".join(q["type"] for q in p)
    if types == "BHBHBH":
        w1, w3, w5 = x[1] - x[0], x[3] - x[2], x[5] - x[4]
        ok = x[2] > x[0] and x[3] > x[1] and x[5] > x[3] and w3 > min(w1, w5) and x[4] > x[1]
        sens = "haussière"
    elif types == "HBHBHB":
        w1, w3, w5 = x[0] - x[1], x[2] - x[3], x[4] - x[5]
        ok = x[2] < x[0] and x[3] < x[1] and x[5] < x[3] and w3 > min(w1, w5) and x[4] < x[1]
        sens = "baissière"
    else:
        return None
    if not ok:
        return None
    return {"sens": sens, "pivots": p, "attendu": "baisse (correction)" if sens == "haussière" else "rebond"}


def support_resistance(piv: list[dict], price: float, n: int = 3) -> dict:
    lv = sorted(q["prix"] for q in piv[-30:])
    sup = [v for v in lv if v < price][-n:][::-1]
    res = [v for v in lv if v > price][:n]
    return {"supports": sup, "resistances": res}


# ------------------------------------------------------------------- signaux
SIGNALS = {
    "elliott": "Fin d'une impulsion en 5 vagues → position inverse (vendre après 5 vagues haussières, acheter après 5 baissières)",
    "tendance": "Suivi de tendance : prix au-dessus de la moyenne 200 et repli sur la moyenne 50 → acheter (et l'inverse)",
    "rsi": "RSI extrême : RSI < 30 → acheter, RSI > 70 → vendre",
    "hasard": "Référence : direction tirée au hasard, mêmes stops et objectifs",
}


def signal_at(d: pd.DataFrame, i: int, kind: str, piv_by_conf: list[dict], rng=None) -> int:
    """+1 acheter, -1 vendre, 0 rien — calculé avec les données jusqu'à la bougie i incluse."""
    r = d.iloc[i]
    if kind == "elliott":
        known = [p for p in piv_by_conf if p["confirme"] <= i]
        if not known or known[-1]["confirme"] != i:
            return 0  # on ne réagit qu'au moment où le 6e pivot vient d'être confirmé
        e = elliott_impulse(known)
        if not e:
            return 0
        return -1 if e["sens"] == "haussière" else 1
    if kind == "tendance":
        if np.isnan(r["sma200"]):
            return 0
        prev = d.iloc[i - 1]
        if r["close"] > r["sma200"] and prev["low"] > prev["sma50"] and r["low"] <= r["sma50"]:
            return 1
        if r["close"] < r["sma200"] and prev["high"] < prev["sma50"] and r["high"] >= r["sma50"]:
            return -1
        return 0
    if kind == "rsi":
        prev = d.iloc[i - 1]
        if prev["rsi"] >= 30 > r["rsi"]:
            return 1
        if prev["rsi"] <= 70 < r["rsi"]:
            return -1
        return 0
    if kind == "hasard":
        return int(rng.choice([-1, 1])) if rng.random() < 0.05 else 0
    return 0


def backtest_signal(df: pd.DataFrame, kind: str, stop_atr: float = 1.5, rr: float = 2.0, max_bars: int = 30,
                    spread: float = 0.0, atr_mult_zz: float = 3.0, seed: int = 0, frais_annuels: float = 0.065,
                    since: str | None = None) -> dict:
    """Simule chaque signal : entrée à l'ouverture de la bougie suivante, stop à
    `stop_atr` x ATR, objectif à `rr` fois le risque, sortie forcée après
    `max_bars` bougies. Résultat en multiples du risque (R), écart achat-vente déduit."""
    d = indicators(df)
    piv = zigzag(d, atr_mult_zz)
    rng = np.random.default_rng(seed)
    start_i = 210 if since is None else max(210, int(d.index.searchsorted(pd.Timestamp(since))))
    o, h, l, c, a = (d[k].to_numpy() for k in ("open", "high", "low", "close", "atr"))
    trades = []
    i = start_i
    while i < len(d) - 2:
        s = signal_at(d, i, kind, piv, rng)
        if s == 0 or np.isnan(a[i]):
            i += 1
            continue
        e = o[i + 1]
        risk = stop_atr * a[i]
        stop = e - s * risk
        tgt = e + s * rr * risk
        res, j_exit = None, None
        for j in range(i + 1, min(i + 1 + max_bars, len(d))):
            hit_stop = (l[j] <= stop) if s == 1 else (h[j] >= stop)
            hit_tgt = (h[j] >= tgt) if s == 1 else (l[j] <= tgt)
            if hit_stop:  # prudence : si les deux sont touchés dans la même bougie, on compte la perte
                res, j_exit = -1.0, j
                break
            if hit_tgt:
                res, j_exit = rr, j
                break
        if res is None:
            j_exit = min(i + max_bars, len(d) - 1)
            res = s * (c[j_exit] - e) / risk
        res -= spread / risk
        # frais de financement de nuit (CFD) : exposition x taux annuel x jours détenus, ramenés au risque
        jours = max(1.0, (d.index[j_exit] - d.index[i + 1]).total_seconds() / 86400)
        res -= e * frais_annuels / 365 * jours / risk
        trades.append({"date": d.index[i + 1], "sens": "achat" if s == 1 else "vente", "R": res,
                       "duree": j_exit - i, "jours": jours})
        i = j_exit + 1  # une seule position à la fois
    t = pd.DataFrame(trades)
    return summarize(t)


def summarize(t: pd.DataFrame, col: str = "R") -> dict:
    if t is None or t.empty:
        return {"n": 0, "trades": t}
    r = t[col].to_numpy()
    eq = np.cumsum(r)
    dd = float(np.max(np.maximum.accumulate(eq) - eq)) if len(eq) else 0.0
    se = r.std(ddof=1) / math.sqrt(len(r)) if len(r) > 1 else float("nan")
    # longue série de pertes : la pire série observée
    worst, cur = 0, 0
    for x in r:
        cur = cur + 1 if x < 0 else 0
        worst = max(worst, cur)
    return {"n": len(r), "taux_reussite": float((r > 0).mean()), "esperance_R": float(r.mean()),
            "t_stat": float(r.mean() / se) if se and se > 0 else float("nan"), "total_R": float(r.sum()),
            "pire_baisse_R": dd, "pire_serie_pertes": worst, "trades": t}


# ---------------------------------------------------------- taille de position
@dataclass
class Sizing:
    quantite: float
    exposition: float          # valeur de la position, en devise du compte
    marge: float
    levier_effectif: float
    perte_si_stop: float
    gain_si_objectif: float
    ratio: float
    frais_nuit: float
    cout_ecart: float
    distance_stop_pct: float


def position_size(capital: float, risque: float, entree: float, stop: float, objectif: float | None,
                  fx_instr_to_compte: float = 1.0, levier_max: float = 20.0, frais_annuels: float = 0.065,
                  spread: float = 0.0) -> Sizing:
    """Taille = risque ÷ distance au stop (convertie dans la devise du compte).
    `fx_instr_to_compte` : 1 unité de la devise de l'instrument = x devise du compte."""
    dist = abs(entree - stop)
    if dist <= 0:
        raise ValueError("Le stop doit être différent du prix d'entrée.")
    qty = risque / (dist * fx_instr_to_compte)
    expo = qty * entree * fx_instr_to_compte
    gain = qty * abs(objectif - entree) * fx_instr_to_compte if objectif else 0.0
    return Sizing(quantite=qty, exposition=expo, marge=expo / levier_max, levier_effectif=expo / capital if capital else 0,
                  perte_si_stop=risque, gain_si_objectif=gain, ratio=gain / risque if risque else 0,
                  frais_nuit=expo * frais_annuels / 365, cout_ecart=qty * spread * fx_instr_to_compte,
                  distance_stop_pct=dist / entree)


def suggest_plan(d: pd.DataFrame, sens: int, stop_atr: float = 1.5, rr: float = 2.0) -> dict:
    r = d.iloc[-1]
    risk = stop_atr * r["atr"]
    e = r["close"]
    return {"sens": "Acheter" if sens == 1 else "Vendre", "entree": e, "stop": e - sens * risk,
            "objectif": e + sens * rr * risk}


# ------------------------------------------------------------------ journal
JOURNAL_SQL = """CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ouvert_le TEXT, instrument TEXT, sens TEXT, setup TEXT,
    entree REAL, stop REAL, objectif REAL, quantite REAL, risque REAL, devise TEXT,
    ferme_le TEXT, sortie REAL, resultat REAL, R REAL, notes TEXT)"""


def journal_init(store):
    store.execute(JOURNAL_SQL)


def journal_add(store, **t):
    journal_init(store)
    cols = ["ouvert_le", "instrument", "sens", "setup", "entree", "stop", "objectif", "quantite", "risque", "devise", "notes"]
    store.execute(f"INSERT INTO trades({','.join(cols)}) VALUES({','.join('?' for _ in cols)})", [t.get(c) for c in cols])


def journal_close(store, trade_id: int, sortie: float, ferme_le: str, fx: float = 1.0):
    row = store.query("SELECT * FROM trades WHERE id=?", (trade_id,))[0]
    sgn = 1 if row["sens"] == "Acheter" else -1
    res = sgn * (sortie - row["entree"]) * row["quantite"] * fx
    r = res / row["risque"] if row["risque"] else None
    store.execute("UPDATE trades SET sortie=?, ferme_le=?, resultat=?, R=? WHERE id=?", (sortie, ferme_le, res, r, trade_id))


def journal_df(store) -> pd.DataFrame:
    journal_init(store)
    return store.query_df("SELECT * FROM trades ORDER BY id DESC")
