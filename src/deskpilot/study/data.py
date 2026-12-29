"""Survivorship-free NSE daily panel: download, clean, adjust, and pick the liquid names.

Backtests on today's listed companies quietly drop every firm that failed. This module keeps
them. It also repairs what raw exchange files get wrong for research: ticker renames that look
like delistings, and corporate actions that look like crashes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from deskpilot.contracts import DeskPilotError, ValidationError

SOURCE_REPO = "https://huggingface.co/datasets/KewAmaj/nse-eod-duckdb"
SOURCE_REVISION = "10645f9dd9ec"
SOURCE_FILE = "nse_eod_adjusted.duckdb"
FIRST_DATE = "2008-06-01"

# NSE stops a share from opening more than 20% below its base price. A lower opening therefore
# means the exchange reset the base price (split, bonus, demerger, special dividend, rights).
# Genuine crashes such as Satyam or Yes Bank open inside the band and fall during the day.
# The upper bound only has to catch share consolidations, which multiply the price.
OPEN_BAND = (0.78, 1.80)
MAX_GAP_DAYS = 10  # After a long suspension, price discovery really can exceed the band.
MIN_BAND_PRICE = 5  # Below this, one 5-paise tick is itself a large percentage move.

LIQUIDITY_SESSIONS = 126
KEEP_RANK = 250  # Keep every company that was ever this liquid; the study trades the top 200.
PANEL_COLUMNS = ("open", "high", "low", "close", "raw_close", "turnover")


def _connect(work_dir: Path, **config: Any) -> duckdb.DuckDBPyConnection:
    settings = {"memory_limit": "2500MB", "temp_directory": str(work_dir / "tmp"), **config}
    return duckdb.connect(config=settings)


def fetch_raw(data_dir: Path, *, revision: str = SOURCE_REVISION) -> Path:
    """Copy only the needed columns out of the remote archive (about 190 MB instead of 2 GB)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "raw.parquet"
    partial = data_dir / "raw.partial.parquet"
    url = f"{SOURCE_REPO}/resolve/{revision}/{SOURCE_FILE}"
    # Remote reads wait on the network, so far more threads than cores is the right setting.
    with _connect(data_dir, threads=24) as con:
        try:
            con.execute("INSTALL httpfs; LOAD httpfs; SET http_retries=5")
            con.execute("SET preserve_insertion_order=false")
            con.execute(f"ATTACH '{url}' AS src (READ_ONLY)")
            con.execute(
                f"""COPY (
                    SELECT trade_date, symbol, series, isin, open, high, low, close, previous_close,
                           turnover, price_adjustment_factor AS factor
                    FROM src.eod_adjusted
                    WHERE series IN ('EQ', 'BE', 'BZ') AND trade_date >= DATE '{FIRST_DATE}'
                ) TO '{partial.as_posix()}' (FORMAT parquet, COMPRESSION zstd)"""
            )
        except duckdb.Error as exc:
            partial.unlink(missing_ok=True)
            raise DeskPilotError(f"Market archive download failed: {str(exc)[:200]}") from None
    partial.replace(target)
    return target


def _resolve_companies(con: duckdb.DuckDBPyConnection) -> int:
    """Create `companies(symbol, company)` so a renamed ticker keeps one continuous history.

    The first seven ISIN characters identify the issuer and survive renames and splits. Files
    before mid-2011 have no ISIN, so older tickers are linked when the archive shows a new ticker
    starting the very next session from exactly the old ticker's last close.
    """
    issuers = con.execute(
        """SELECT symbol, arg_max(left(isin, 7), trade_date) AS issuer
           FROM bars WHERE isin <> '' GROUP BY symbol"""
    ).fetchall()
    company = {str(symbol): str(issuer) for symbol, issuer in issuers}
    renames = con.execute(
        """WITH sessions AS (
               SELECT d, lead(d) OVER (ORDER BY d) AS next_d
               FROM (SELECT DISTINCT trade_date AS d FROM bars)),
           ended AS (
               SELECT symbol, max(trade_date) AS d, arg_max(close, trade_date) AS px
               FROM bars GROUP BY symbol),
           began AS (
               SELECT symbol, min(trade_date) AS d, arg_min(previous_close, trade_date) AS px
               FROM bars GROUP BY symbol)
           SELECT ended.symbol, began.symbol, ended.d FROM ended
           JOIN sessions ON sessions.d = ended.d
           JOIN began ON began.d = sessions.next_d AND abs(began.px / ended.px - 1) < 1e-6
           ORDER BY ended.d DESC"""
    ).fetchall()
    linked = 0
    # Newest first, so a chain such as A -> B -> C resolves in one pass.
    for old, new, _ in renames:
        if str(old) not in company:
            company[str(old)] = company.get(str(new), str(new))
            linked += 1
    symbols = [str(r[0]) for r in con.execute("SELECT DISTINCT symbol FROM bars").fetchall()]
    frame = pd.DataFrame({"symbol": symbols, "company": [company.get(s, s) for s in symbols]})
    con.register("companies_frame", frame)
    con.execute("CREATE TABLE companies AS SELECT * FROM companies_frame")
    return linked


def build_panel(raw_path: Path, panel_path: Path) -> dict[str, Any]:
    """Turn raw exchange rows into one adjusted history per company and report data quality."""
    if not raw_path.exists():
        raise ValidationError(f"{raw_path} not found. Run `deskpilot study fetch` first.")
    raw = f"'{raw_path.as_posix()}'"
    partial = panel_path.with_suffix(".partial")
    low, high = OPEN_BAND
    with _connect(panel_path.parent) as con:

        def one(sql: str) -> Any:
            row = con.execute(sql).fetchone()
            assert row is not None
            return row[0]

        # Rights entitlements and funds are not shares; INE...01 marks ordinary equity.
        con.execute(
            f"""CREATE TABLE bars AS
                SELECT trade_date, symbol, series, coalesce(isin, '') AS isin, open, high, low,
                       close, previous_close, turnover, factor
                FROM {raw}
                WHERE symbol NOT LIKE '%-RE%' AND least(open, high, low, close) > 0
                  AND (coalesce(isin, '') = '' OR isin LIKE 'INE____01___')
                  AND symbol NOT IN (SELECT DISTINCT symbol FROM {raw} WHERE isin LIKE 'INF%')"""
        )
        linked = _resolve_companies(con)
        # Pick the companies first so every later step handles half the rows.
        con.execute(
            f"""CREATE TABLE kept AS
                SELECT DISTINCT company FROM (
                    SELECT company, rank() OVER (
                        PARTITION BY trade_date ORDER BY liquidity DESC) AS r
                    FROM (SELECT company, trade_date, median(turnover) OVER (
                              PARTITION BY company ORDER BY trade_date
                              ROWS BETWEEN {LIQUIDITY_SESSIONS - 1} PRECEDING AND CURRENT ROW
                          ) AS liquidity
                          FROM bars JOIN companies USING (symbol)))
                WHERE r <= {KEEP_RANK}"""
        )
        con.execute(
            f"""CREATE TABLE adjusted AS
                WITH joined AS (
                    SELECT bars.*, company FROM bars JOIN companies USING (symbol)
                    JOIN kept USING (company)
                    QUALIFY row_number() OVER (
                        PARTITION BY company, trade_date ORDER BY turnover DESC, symbol) = 1),
                stepped AS (
                    SELECT *, lag(close) OVER w AS last_close,
                           trade_date - lag(trade_date) OVER w AS gap,
                           -- Archive factors restart at a rename: trust steps within one ticker.
                           CASE WHEN symbol = lag(symbol) OVER w
                                THEN factor / lag(factor) OVER w ELSE 1 END AS step
                    FROM joined WINDOW w AS (PARTITION BY company ORDER BY trade_date)),
                flagged AS (
                    SELECT *, coalesce(
                        gap <= {MAX_GAP_DAYS} AND last_close >= {MIN_BAND_PRICE}
                        AND (open * step / last_close NOT BETWEEN {low} AND {high}),
                        false) AS inferred
                    FROM stepped)
                SELECT *, CASE WHEN last_close IS NULL THEN 1
                               WHEN inferred THEN close / open
                               ELSE close * step / last_close END AS growth
                FROM flagged"""
        )
        con.execute("DROP TABLE bars")
        con.execute(
            """CREATE TABLE panel AS
               WITH names AS (
                   SELECT company, arg_max(symbol, trade_date) AS name
                   FROM adjusted GROUP BY company),
               priced AS (
                   SELECT *, first_value(close) OVER w * exp(sum(ln(growth)) OVER w) / close
                       AS scale
                   FROM adjusted WINDOW w AS (
                       PARTITION BY company ORDER BY trade_date
                       ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW))
               SELECT trade_date AS date, name AS symbol, series = 'EQ' AS normal,
                      CAST(open * scale AS FLOAT) AS open, CAST(high * scale AS FLOAT) AS high,
                      CAST(low * scale AS FLOAT) AS low, CAST(close * scale AS FLOAT) AS close,
                      CAST(close AS FLOAT) AS raw_close, CAST(turnover AS FLOAT) AS turnover
               FROM priced JOIN names USING (company)"""
        )
        if one("SELECT count(*) - count(DISTINCT (date, symbol)) FROM panel"):
            raise ValidationError("Two companies ended up sharing one ticker on the same day.")
        con.execute(
            f"""COPY (SELECT * FROM panel ORDER BY symbol, date)
                TO '{partial.as_posix()}' (FORMAT parquet, COMPRESSION zstd)"""
        )
        partial.replace(panel_path)
        last_date = one("SELECT max(date) FROM panel")
        return {
            "source": SOURCE_REPO,
            "source_revision": SOURCE_REVISION,
            "raw_rows": one(f"SELECT count(*) FROM {raw}"),
            "companies_seen": one("SELECT count(DISTINCT company) FROM companies"),
            "companies_kept": one("SELECT count(DISTINCT symbol) FROM panel"),
            "companies_kept_no_longer_trading": one(
                f"""SELECT count(*) FROM (
                        SELECT symbol FROM panel GROUP BY symbol
                        HAVING max(date) < DATE '{last_date}' - INTERVAL 30 DAY)"""
            ),
            "panel_rows": one("SELECT count(*) FROM panel"),
            "sessions": one("SELECT count(DISTINCT date) FROM panel"),
            "first_date": str(one("SELECT min(date) FROM panel")),
            "last_date": str(last_date),
            "renamed_tickers_merged": one(
                "SELECT count(*) - count(DISTINCT company) FROM companies"
            ),
            "renames_linked_by_price": linked,
            "corporate_actions_recorded": one(
                "SELECT count(*) FROM adjusted WHERE abs(step - 1) > 0.001 AND NOT inferred"
            ),
            "corporate_actions_inferred": one("SELECT count(*) FROM adjusted WHERE inferred"),
        }


class Panel:
    """Dates by companies matrices. Missing sessions are NaN, never silently filled."""

    def __init__(self, dates: Sequence[str], symbols: Sequence[str], **fields: np.ndarray) -> None:
        self.dates = list(dates)
        self.symbols = list(symbols)
        shape = (len(self.dates), len(self.symbols))
        missing = [c for c in (*PANEL_COLUMNS, "normal") if c not in fields]
        if missing or any(v.shape != shape for v in fields.values()):
            raise ValidationError(f"Panel needs {shape} matrices for {PANEL_COLUMNS} and normal.")
        self.open, self.high, self.low = fields["open"], fields["high"], fields["low"]
        self.close, self.raw_close = fields["close"], fields["raw_close"]
        self.turnover, self.normal = fields["turnover"], fields["normal"].astype(bool)

    def until(self, last_date: str) -> Panel:
        """Physically drop everything after `last_date`, so later code cannot read it."""
        n = int(np.searchsorted(np.array(self.dates), last_date, side="right"))
        fields = {c: getattr(self, c)[:n].copy() for c in (*PANEL_COLUMNS, "normal")}
        return Panel(self.dates[:n], self.symbols, **fields)

    def only(self, companies: np.ndarray) -> Panel:
        """Keep the given columns; everything downstream then handles smaller matrices."""
        fields = {c: getattr(self, c)[:, companies] for c in (*PANEL_COLUMNS, "normal")}
        return Panel(self.dates, np.array(self.symbols)[companies].tolist(), **fields)

    def index_of(self, date: str) -> int:
        """Position of the first session on or after `date`."""
        return int(np.searchsorted(np.array(self.dates), date, side="left"))

    def sha256(self) -> str:
        digest = hashlib.sha256(json.dumps([self.dates, self.symbols]).encode())
        for column in (*PANEL_COLUMNS, "normal"):
            digest.update(np.ascontiguousarray(getattr(self, column)).tobytes())
        return digest.hexdigest()


def load_panel(panel_path: Path) -> Panel:
    if not panel_path.exists():
        raise ValidationError(f"{panel_path} not found. Run `deskpilot study fetch` first.")
    frame = pd.read_parquet(panel_path)
    dates = pd.Index(sorted(frame["date"].unique()))
    symbols = pd.Index(sorted(frame["symbol"].unique()))
    rows, cols = dates.get_indexer(frame["date"]), symbols.get_indexer(frame["symbol"])
    fields: dict[str, np.ndarray] = {}
    for column in PANEL_COLUMNS:
        matrix = np.full((len(dates), len(symbols)), np.nan, dtype=np.float32)
        matrix[rows, cols] = frame[column].to_numpy(dtype=np.float32)
        fields[column] = matrix
    normal = np.zeros((len(dates), len(symbols)), dtype=bool)
    normal[rows, cols] = frame["normal"].to_numpy(dtype=bool)
    return Panel(
        [str(d)[:10] for d in dates], symbols.astype(str).tolist(), normal=normal, **fields
    )
