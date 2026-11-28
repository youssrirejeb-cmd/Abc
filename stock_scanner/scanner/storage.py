"""Stockage local SQLite.

Les séries de prix et les faits comptables SEC sont stockés sous forme de
blobs compressés (un par société) pour rester compacts et rapides même avec
plusieurs milliers de sociétés ; le reste (sociétés, scores, watchlist,
alertes, runs, backtests) est stocké en tables relationnelles classiques.
"""
from __future__ import annotations

import io
import json
import sqlite3
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    ticker TEXT PRIMARY KEY,
    cik INTEGER,
    name TEXT,
    exchange TEXT,
    sector TEXT,
    industry TEXT,
    country TEXT,
    currency TEXT,
    in_sp500 INTEGER DEFAULT 0,
    in_ndx INTEGER DEFAULT 0,
    is_failure_case INTEGER DEFAULT 0,
    source TEXT,               -- sec | yahoo
    summary TEXT,
    info_json TEXT,
    info_updated TEXT,
    est_market_cap REAL,
    active INTEGER DEFAULT 1,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_companies_cik ON companies(cik);

CREATE TABLE IF NOT EXISTS price_blobs (
    ticker TEXT PRIMARY KEY,
    data BLOB,
    first_date TEXT,
    last_date TEXT,
    fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS fundamentals_blobs (
    key TEXT PRIMARY KEY,      -- "CIK0000320193" ou "YF:SU.PA"
    data BLOB,
    currency TEXT,
    fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    status TEXT,
    n_universe INTEGER,
    n_analyzed INTEGER,
    n_opportunities INTEGER,
    message TEXT
);

CREATE TABLE IF NOT EXISTS scores (
    run_id INTEGER,
    ticker TEXT,
    as_of TEXT,
    global_score REAL,
    quality REAL, strength REAL, valuation REAL, growth REAL, potential REAL,
    moat REAL, discount REAL, catalysts REAL, risk REAL,
    coverage REAL,
    is_opportunity INTEGER,
    profiles TEXT,
    risk_level TEXT,
    potential_label TEXT,
    market_cap REAL,
    price REAL,
    drawdown REAL,
    revenue_growth REAL,
    ev_sales REAL,
    pe REAL,
    personal_score REAL,
    conviction INTEGER,
    turnaround REAL,
    details_json TEXT,
    PRIMARY KEY (run_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_scores_ticker ON scores(ticker);

CREATE TABLE IF NOT EXISTS watchlist (
    ticker TEXT PRIMARY KEY,
    added_at TEXT,
    note TEXT,
    target_price REAL,
    alert_score_below REAL,
    alert_score_above REAL,
    added_score REAL,
    added_price REAL,
    conviction INTEGER DEFAULT 3      -- note de conviction personnelle 1..5
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT,
    run_id INTEGER,
    ticker TEXT,
    kind TEXT,
    message TEXT,
    seen INTEGER DEFAULT 0,
    sent INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS backtests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT,
    params_json TEXT,
    results_json TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS llm_analyses (
    ticker TEXT PRIMARY KEY,
    created_at TEXT,
    model TEXT,
    content TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Storage:
    """Accès thread-safe à la base SQLite locale."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Ajoute les colonnes apparues dans les versions récentes."""
        wanted = {"watchlist": {"conviction": "INTEGER DEFAULT 3"},
                  "scores": {"personal_score": "REAL", "conviction": "INTEGER", "turnaround": "REAL"}}
        for table, cols in wanted.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for c, typ in cols.items():
                if c not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {c} {typ}")

    # ------------------------------------------------------------------ utils
    def execute(self, sql: str, params: Iterable = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            self.conn.commit()
            return cur

    def executemany(self, sql: str, rows: Iterable[Iterable]) -> None:
        with self._lock:
            self.conn.executemany(sql, [tuple(r) for r in rows])
            self.conn.commit()

    def query(self, sql: str, params: Iterable = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def query_df(self, sql: str, params: Iterable = ()) -> pd.DataFrame:
        with self._lock:
            return pd.read_sql_query(sql, self.conn, params=tuple(params))

    def close(self):
        with self._lock:
            self.conn.close()

    # --------------------------------------------------------------------- kv
    def kv_set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json.dumps(value, default=str), now_iso()),
        )

    def kv_get(self, key: str, default: Any = None) -> Any:
        rows = self.query("SELECT value FROM kv WHERE key=?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value"])
        except (TypeError, json.JSONDecodeError):
            return default

    # -------------------------------------------------------------- companies
    COMPANY_COLS = [
        "ticker", "cik", "name", "exchange", "sector", "industry", "country", "currency",
        "in_sp500", "in_ndx", "is_failure_case", "source", "summary", "info_json",
        "info_updated", "est_market_cap", "active", "updated_at",
    ]

    def upsert_companies(self, records: list[dict]) -> None:
        if not records:
            return
        with self._lock:
            for r in records:
                r = dict(r)
                r["updated_at"] = now_iso()
                cols = [c for c in self.COMPANY_COLS if c in r]
                placeholders = ",".join("?" for _ in cols)
                updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "ticker")
                self.conn.execute(
                    f"INSERT INTO companies({','.join(cols)}) VALUES({placeholders}) "
                    f"ON CONFLICT(ticker) DO UPDATE SET {updates}",
                    [r[c] for c in cols],
                )
            self.conn.commit()

    def companies_df(self, active_only: bool = True) -> pd.DataFrame:
        sql = "SELECT * FROM companies" + (" WHERE active=1" if active_only else "")
        df = self.query_df(sql)
        return df.astype(object).where(df.notna(), None)  # NaN -> None (textes et nombres manquants)

    def company(self, ticker: str) -> dict | None:
        rows = self.query("SELECT * FROM companies WHERE ticker=?", (ticker,))
        return dict(rows[0]) if rows else None

    # ----------------------------------------------------------------- prices
    @staticmethod
    def _encode_prices(df: pd.DataFrame) -> bytes:
        buf = io.BytesIO()
        idx = pd.DatetimeIndex(df.index)
        np.savez_compressed(
            buf,
            date=idx.values.astype("datetime64[D]").astype(np.int64),
            close=df["close"].to_numpy(dtype=np.float64),
            adj_close=df["adj_close"].to_numpy(dtype=np.float64),
            split=df["split"].to_numpy(dtype=np.float64),
            dividend=df["dividend"].to_numpy(dtype=np.float64),
            volume=df["volume"].to_numpy(dtype=np.float64),
        )
        return buf.getvalue()

    @staticmethod
    def _decode_prices(blob: bytes) -> pd.DataFrame:
        with np.load(io.BytesIO(blob), allow_pickle=False) as z:
            idx = pd.to_datetime(z["date"].astype("datetime64[D]"))
            return pd.DataFrame(
                {
                    "close": z["close"],
                    "adj_close": z["adj_close"],
                    "split": z["split"],
                    "dividend": z["dividend"],
                    "volume": z["volume"],
                },
                index=idx,
            )

    def save_prices(self, ticker: str, df: pd.DataFrame) -> None:
        if df is None or df.empty:
            return
        blob = self._encode_prices(df)
        self.execute(
            "INSERT INTO price_blobs(ticker,data,first_date,last_date,fetched_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(ticker) DO UPDATE SET data=excluded.data, first_date=excluded.first_date, "
            "last_date=excluded.last_date, fetched_at=excluded.fetched_at",
            (ticker, blob, str(df.index[0].date()), str(df.index[-1].date()), now_iso()),
        )

    def load_prices(self, ticker: str) -> pd.DataFrame | None:
        rows = self.query("SELECT data FROM price_blobs WHERE ticker=?", (ticker,))
        if not rows or rows[0]["data"] is None:
            return None
        return self._decode_prices(rows[0]["data"])

    def price_meta(self) -> pd.DataFrame:
        return self.query_df("SELECT ticker, first_date, last_date, fetched_at FROM price_blobs")

    # ----------------------------------------------------------- fundamentals
    def save_fundamentals(self, key: str, payload: dict, currency: str | None) -> None:
        blob = zlib.compress(json.dumps(payload, separators=(",", ":")).encode(), 6)
        self.execute(
            "INSERT INTO fundamentals_blobs(key,data,currency,fetched_at) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET data=excluded.data, currency=excluded.currency, "
            "fetched_at=excluded.fetched_at",
            (key, blob, currency, now_iso()),
        )

    def load_fundamentals(self, key: str) -> dict | None:
        rows = self.query("SELECT data FROM fundamentals_blobs WHERE key=?", (key,))
        if not rows or rows[0]["data"] is None:
            return None
        return json.loads(zlib.decompress(rows[0]["data"]))

    def fundamentals_meta(self) -> pd.DataFrame:
        return self.query_df("SELECT key, currency, fetched_at FROM fundamentals_blobs")

    # ------------------------------------------------------------------- runs
    def start_run(self) -> int:
        cur = self.execute("INSERT INTO runs(started_at,status) VALUES(?,?)", (now_iso(), "running"))
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, n_universe: int, n_analyzed: int,
                   n_opps: int, message: str = "") -> None:
        self.execute(
            "UPDATE runs SET finished_at=?, status=?, n_universe=?, n_analyzed=?, n_opportunities=?, message=? "
            "WHERE run_id=?",
            (now_iso(), status, n_universe, n_analyzed, n_opps, message, run_id),
        )

    def latest_run_id(self, status: str = "done") -> int | None:
        rows = self.query("SELECT run_id FROM runs WHERE status=? ORDER BY run_id DESC LIMIT 1", (status,))
        return int(rows[0]["run_id"]) if rows else None

    def previous_run_id(self, run_id: int) -> int | None:
        rows = self.query(
            "SELECT run_id FROM runs WHERE status='done' AND run_id<? ORDER BY run_id DESC LIMIT 1", (run_id,)
        )
        return int(rows[0]["run_id"]) if rows else None

    def runs_df(self) -> pd.DataFrame:
        return self.query_df("SELECT * FROM runs ORDER BY run_id DESC")

    # ----------------------------------------------------------------- scores
    SCORE_COLS = [
        "run_id", "ticker", "as_of", "global_score", "quality", "strength", "valuation", "growth",
        "potential", "moat", "discount", "catalysts", "risk", "coverage", "is_opportunity", "profiles",
        "risk_level", "potential_label", "market_cap", "price", "drawdown", "revenue_growth",
        "ev_sales", "pe", "personal_score", "conviction", "turnaround", "details_json",
    ]

    def save_scores(self, rows: list[dict]) -> None:
        cols = self.SCORE_COLS
        self.executemany(
            f"INSERT OR REPLACE INTO scores({','.join(cols)}) VALUES({','.join('?' for _ in cols)})",
            [[r.get(c) for c in cols] for r in rows],
        )

    def scores_df(self, run_id: int | None = None, with_details: bool = False) -> pd.DataFrame:
        run_id = run_id or self.latest_run_id()
        if run_id is None:
            return pd.DataFrame()
        cols = "s.*" if with_details else ", ".join(f"s.{c}" for c in self.SCORE_COLS if c != "details_json")
        return self.query_df(
            f"SELECT {cols}, c.name, c.sector, c.industry, c.country, c.exchange, c.in_sp500, c.in_ndx "
            "FROM scores s LEFT JOIN companies c ON c.ticker=s.ticker WHERE s.run_id=?",
            (run_id,),
        )

    def score_details(self, ticker: str, run_id: int | None = None) -> dict | None:
        run_id = run_id or self.latest_run_id()
        rows = self.query("SELECT details_json FROM scores WHERE run_id=? AND ticker=?", (run_id, ticker))
        if not rows or not rows[0]["details_json"]:
            return None
        return json.loads(rows[0]["details_json"])

    def score_history(self, ticker: str) -> pd.DataFrame:
        return self.query_df(
            "SELECT r.run_id, r.started_at, s.global_score, s.quality, s.valuation, s.growth, s.potential, "
            "s.risk, s.price FROM scores s JOIN runs r ON r.run_id=s.run_id WHERE s.ticker=? ORDER BY r.run_id",
            (ticker,),
        )
