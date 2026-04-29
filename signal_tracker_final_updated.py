# -*- coding: utf-8 -*-
"""signal_tracker_final_updated.py

Signal Tracker for "Higher Trade and Delivery Quantity" style daily CSV exports.

What this script does
---------------------
1) Reads report-style CSV exports that may include metadata/title rows, inconsistent delimiters,
   encoding/BOM issues, or malformed rows.
2) Normalizes the report schema into a consistent set of fields.
3) Computes delivery/trade multipliers (either from report-provided multiples or a rolling baseline).
4) Classifies signals into Accumulation / Momentum / Overbought / Oversold using fixed thresholds.
5) Maintains a lifecycle tracker (New / Continuation / Breakout, Active / Exhausted / Resolved).
6) Exports a per-date PDF report into an output folder.

Usage
-----
python signal_tracker_final_updated.py

Optional:
python signal_tracker_final_updated.py --data-folder daily_data --output-folder reports --save-tracker --verbose

Notes
-----
- Defensive against messy CSV exports.
- Dtypes in the lifecycle tracker are fixed to avoid pandas dtype inference issues.
"""

from __future__ import annotations

import argparse
import csv
import re
from dataclasses import dataclass
from datetime import date as dt_date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle


# -----------------------------
# Thresholds (kept unchanged)
# -----------------------------
ACCUM_MIN_DELIV_MULT = 4.0
ACCUM_MIN_DELIV_RATIO = 0.50
ACCUM_MAX_PRICE_CHANGE = 0.03

MOM_MIN_PRICE_CHANGE = 0.03
MOM_MIN_VOL_MULT = 5.0
MOM_MIN_DELIV_RATIO = 0.30

OVRB_MIN_PRICE_INCR = 0.03
OVRB_MIN_VOL_MULT = 4.0
OVRB_MAX_DELIV_RATIO = 0.30

OVSD_MIN_PRICE_DROP = -0.05
OVSD_MIN_VOL_MULT = 4.0
OVSD_MAX_DELIV_RATIO = 0.50


# -----------------------------
# Config
# -----------------------------
DEFAULT_PATTERN = "HigherTradeandDeliveryQuantity_*.csv"
BASELINE_WINDOW_DAYS = 5  # rolling baseline window to compute X multiples when report doesn't provide them


@dataclass
class ParseChoice:
    score: int
    encoding: str
    sep: str
    header_row: int


# -----------------------------
# Robust CSV Reader
# -----------------------------

def read_csv_robust(file_path: str | Path,
                    *,
                    max_scan_lines: int = 80,
                    max_skiprows: int = 80,
                    verbose: bool = False) -> pd.DataFrame:
    """Robust CSV reader for report-style exports.

    Handles:
      - Metadata/title rows above the real header
      - Different delimiters (, ; tab |)
      - BOM / mixed encodings
      - Malformed lines (skips bad lines with python engine)

    Returns a DataFrame (may be empty if parsing fails).
    """
    file_path = Path(file_path)

    candidate_seps = [",", ";", "\t", "|"]
    encodings_to_try = ["utf-8-sig", "utf-8", "cp1252", "latin1"]

    # Markers indicating likely header row for this report
    header_markers = {
        "Symbol", "SYMBOL", "Stock", "STOCK",
        "Delivered", "DELIVERED", "Delv Time", "DELV TIME",
        "Traded Qt", "TRADED QT", "Traded Qty", "TRADED QTY",
        "Chg %", "CHG %", "Close", "CLOSE"
    }

    def _read_first_lines(enc: str) -> List[str]:
        with file_path.open("r", encoding=enc, errors="replace") as fh:
            lines = []
            for _ in range(max_scan_lines):
                ln = fh.readline()
                if not ln:
                    break
                lines.append(ln.rstrip("\n"))
            return lines

    def _split_csv(line: str, sep: str) -> List[str]:
        try:
            return next(csv.reader([line], delimiter=sep))
        except Exception:
            return line.split(sep)

    def _score_header(fields: List[str]) -> int:
        if not fields:
            return -1
        cleaned = [f.strip().strip('"').strip("'") for f in fields]
        marker_hits = sum(1 for f in cleaned if f in header_markers)
        non_empty = sum(1 for f in cleaned if f)
        return marker_hits * 100 + non_empty

    def _read_with_pandas(enc: str, sep: str, skiprows: int) -> pd.DataFrame:
        kwargs = dict(
            encoding=enc,
            engine="python",
            sep=sep,
            skiprows=skiprows,
        )
        try:
            kwargs["on_bad_lines"] = "skip"
            return pd.read_csv(file_path, **kwargs)
        except TypeError:
            # Older pandas
            kwargs.pop("on_bad_lines", None)
            kwargs["error_bad_lines"] = False
            kwargs["warn_bad_lines"] = False
            return pd.read_csv(file_path, **kwargs)

    # Optional delimiter sniffing to prioritize order
    sniffed_first: Optional[str] = None
    for enc in encodings_to_try:
        try:
            lines = _read_first_lines(enc)
            sample = "\n".join([ln for ln in lines if ln.strip()][:10])
            if sample:
                dialect = csv.Sniffer().sniff(sample, delimiters=candidate_seps)
                if dialect.delimiter in candidate_seps:
                    sniffed_first = dialect.delimiter
            break
        except Exception:
            continue

    if sniffed_first:
        candidate_seps = [sniffed_first] + [s for s in candidate_seps if s != sniffed_first]

    best: Optional[ParseChoice] = None
    last_error: Optional[Exception] = None

    for enc in encodings_to_try:
        try:
            lines = _read_first_lines(enc)
        except Exception as e:
            last_error = e
            continue

        for sep in candidate_seps:
            for i in range(min(max_skiprows, len(lines))):
                ln = lines[i].strip()
                if not ln:
                    continue
                fields = _split_csv(ln, sep)
                score = _score_header(fields)
                if len(fields) >= 4 and score > 0:
                    if best is None or score > best.score:
                        best = ParseChoice(score=score, encoding=enc, sep=sep, header_row=i)

    if best is not None:
        try:
            if verbose:
                print(f"[read_csv_robust] Using enc={best.encoding}, sep={repr(best.sep)}, skiprows={best.header_row} for {file_path.name}")
            df = _read_with_pandas(best.encoding, best.sep, best.header_row)
            return _post_clean_df(df)
        except Exception as e:
            last_error = e

    # Brute force fallback
    for enc in encodings_to_try:
        for sep in candidate_seps:
            for skip in range(0, max_skiprows + 1):
                try:
                    df = _read_with_pandas(enc, sep, skip)
                    df = _post_clean_df(df)
                    if len(df.columns) >= 4:
                        return df
                except Exception as e:
                    last_error = e
                    continue

    # Final attempt: let pandas infer delimiter
    for enc in encodings_to_try:
        try:
            df = pd.read_csv(file_path, encoding=enc, engine="python", sep=None)
            return _post_clean_df(df)
        except Exception as e:
            last_error = e

    raise last_error or RuntimeError(f"Failed to read CSV: {file_path}")


def _post_clean_df(df: pd.DataFrame) -> pd.DataFrame:
    """Common cleanup for messy exports."""
    if df is None:
        return pd.DataFrame()

    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]

    # Drop unnamed and fully empty columns
    df = df.loc[:, ~pd.Series(df.columns).astype(str).str.match(r"^Unnamed", na=False).values]
    df = df.dropna(axis=1, how="all")

    # Drop empty rows
    df = df.dropna(axis=0, how="all")

    # Strip whitespace in strings
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].astype(str).str.strip()

    # Remove repeated header rows inside data
    colset = set(df.columns)

    def _is_repeated_header(row: pd.Series) -> bool:
        vals = set(str(v).strip() for v in row.values)
        inter = len(colset.intersection(vals))
        return inter >= max(2, int(0.5 * len(colset)))

    if len(df) > 0:
        mask = df.apply(_is_repeated_header, axis=1)
        if mask.any():
            df = df.loc[~mask].copy()

    return df.reset_index(drop=True)


# -----------------------------
# Normalization / Numeric Utils
# -----------------------------

def _col_lookup(df: pd.DataFrame, patterns: List[str]) -> Optional[str]:
    """Find a column by regex patterns (case-insensitive)."""
    cols = list(df.columns)
    for pat in patterns:
        rx = re.compile(pat, re.IGNORECASE)
        for c in cols:
            cc = str(c).strip()
            if rx.fullmatch(cc) or rx.search(cc):
                return c
    return None


def _to_num(series: pd.Series) -> pd.Series:
    """Convert common numeric strings (commas, %, blanks) to float."""
    s = series.astype(str)
    s = s.str.replace(",", "", regex=False)
    s = s.str.replace("%", "", regex=False)
    s = s.str.replace(r"\s+", " ", regex=True).str.strip()
    return pd.to_numeric(s, errors="coerce")


def normalize_report_schema(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Normalize the report schema to:
      Stock, DeliveredX, TradedX, Delivery%, PriceChange

    Also keeps DeliveredQty and TradedQty when available.
    """
    df = raw_df.copy()
    df.columns = [str(c).strip() for c in df.columns]

    required = {"Stock", "DeliveredX", "TradedX", "Delivery%", "PriceChange"}
    if required.issubset(set(df.columns)):
        out = df[["Stock", "DeliveredX", "TradedX", "Delivery%", "PriceChange"]].copy()
        out["Stock"] = out["Stock"].astype(str).str.strip()
        for c in ["DeliveredX", "TradedX", "Delivery%", "PriceChange"]:
            out[c] = pd.to_numeric(out[c], errors="coerce")
        return out.replace([np.inf, -np.inf], np.nan)

    col_symbol = _col_lookup(df, [r"^symbol$", r"^stock$", r"^ticker$", r"symbol with comma"]) or (df.columns[0] if len(df.columns) else None)

    col_delivered_qty = _col_lookup(df, [r"deliv.*qty", r"^delivered$", r"^delivered qty$", r"^delivery qty$", r"^deliv\.?\s*qty$"])
    col_traded_qty = _col_lookup(df, [r"traded.*qty", r"^traded qt$", r"^traded qty$", r"tottrdqty", r"total.*traded"])

    col_delv_mult = _col_lookup(df, [r"delv\s*time", r"deliv.*time", r"deliv.*mult", r"^deliveredx$"])
    col_trd_mult = _col_lookup(df, [r"traded\s*tir", r"traded.*mult", r"^tradedx$"])

    col_avg_delv = _col_lookup(df, [r"avg\s*delv", r"avg\s*deliv"])
    col_avg_trd = _col_lookup(df, [r"avg\s*trade", r"avg\s*traded"])

    col_chg = _col_lookup(df, [r"chg\s*%", r"chg%", r"%\s*chng", r"pchng", r"change\s*%"])

    out = pd.DataFrame()
    out["Stock"] = df[col_symbol].astype(str).str.strip() if col_symbol in df.columns else ""

    out["DeliveredQty"] = _to_num(df[col_delivered_qty]) if col_delivered_qty in df.columns else np.nan
    out["TradedQty"] = _to_num(df[col_traded_qty]) if col_traded_qty in df.columns else np.nan

    # Delivery ratio
    if col_delivered_qty in df.columns and col_traded_qty in df.columns:
        denom = _to_num(df[col_traded_qty]).replace(0, np.nan)
        out["Delivery%"] = _to_num(df[col_delivered_qty]) / denom
    else:
        col_delv_pct = _col_lookup(df, [r"deliv.*%", r"delivery%", r"%\s*deliv"])
        if col_delv_pct in df.columns:
            pct = _to_num(df[col_delv_pct])
            out["Delivery%"] = np.where(pct > 1.5, pct / 100.0, pct)
        else:
            out["Delivery%"] = np.nan

    out["PriceChange"] = (_to_num(df[col_chg]) / 100.0) if col_chg in df.columns else np.nan

    # Multipliers
    if col_delv_mult in df.columns:
        out["DeliveredX"] = _to_num(df[col_delv_mult])
    elif col_delivered_qty in df.columns and col_avg_delv in df.columns:
        denom = _to_num(df[col_avg_delv]).replace(0, np.nan)
        out["DeliveredX"] = _to_num(df[col_delivered_qty]) / denom
    else:
        out["DeliveredX"] = np.nan

    if col_trd_mult in df.columns:
        out["TradedX"] = _to_num(df[col_trd_mult])
    elif col_traded_qty in df.columns and col_avg_trd in df.columns:
        denom = _to_num(df[col_avg_trd]).replace(0, np.nan)
        out["TradedX"] = _to_num(df[col_traded_qty]) / denom
    else:
        out["TradedX"] = np.nan

    return out.replace([np.inf, -np.inf], np.nan)


# -----------------------------
# Multipliers via rolling history
# -----------------------------

def augment_with_history_multipliers(df: pd.DataFrame,
                                     history: Dict[str, Dict[str, List[float]]],
                                     *,
                                     window: int = BASELINE_WINDOW_DAYS) -> pd.DataFrame:
    """Fill DeliveredX/TradedX if missing using a rolling baseline of DeliveredQty/TradedQty."""
    out = df.copy()
    out["Stock"] = out["Stock"].astype(str).str.strip()

    for col in ["DeliveredQty", "TradedQty", "DeliveredX", "TradedX"]:
        if col not in out.columns:
            out[col] = np.nan
        out[col] = pd.to_numeric(out[col], errors="coerce")

    delivered_arr = out["DeliveredQty"].to_numpy()
    traded_arr = out["TradedQty"].to_numpy()

    for i, stock in enumerate(out["Stock"].tolist()):
        if not stock or stock.lower() == "nan":
            continue
        hist = history.setdefault(stock, {"delivered": [], "traded": []})

        if (pd.isna(out.at[i, "DeliveredX"]) or out.at[i, "DeliveredX"] == 0) and not pd.isna(delivered_arr[i]):
            baseline = np.nanmean(hist["delivered"][-window:]) if hist["delivered"] else np.nan
            out.at[i, "DeliveredX"] = 1.0 if pd.isna(baseline) or baseline <= 0 else float(delivered_arr[i]) / float(baseline)

        if (pd.isna(out.at[i, "TradedX"]) or out.at[i, "TradedX"] == 0) and not pd.isna(traded_arr[i]):
            baseline = np.nanmean(hist["traded"][-window:]) if hist["traded"] else np.nan
            out.at[i, "TradedX"] = 1.0 if pd.isna(baseline) or baseline <= 0 else float(traded_arr[i]) / float(baseline)

    # Update history
    for i, stock in enumerate(out["Stock"].tolist()):
        if not stock or stock.lower() == "nan":
            continue
        hist = history.setdefault(stock, {"delivered": [], "traded": []})
        dv = out.at[i, "DeliveredQty"]
        tv = out.at[i, "TradedQty"]
        if not pd.isna(dv) and dv > 0:
            hist["delivered"].append(float(dv))
        if not pd.isna(tv) and tv > 0:
            hist["traded"].append(float(tv))

    return out


# -----------------------------
# Signal Classification
# -----------------------------

def classify_signals(df: pd.DataFrame) -> Dict[str, set]:
    """Classify each stock into Accumulation / Momentum / Overbought / Oversold."""
    signals = {"Accumulation": set(), "Momentum": set(), "Overbought": set(), "Oversold": set()}

    if df is None or df.empty:
        return signals

    work = df.copy()
    if "Stock" not in work.columns:
        return signals

    for col in ["DeliveredX", "TradedX", "Delivery%", "PriceChange"]:
        if col not in work.columns:
            work[col] = 0.0
        work[col] = pd.to_numeric(work[col], errors="coerce").fillna(0.0)

    work["Stock"] = work["Stock"].astype(str).str.strip()

    for _, row in work.iterrows():
        stock = row.get("Stock")
        if pd.isna(stock) or str(stock).strip() == "" or str(stock).lower() == "nan":
            continue

        dv_mult = float(row.get("DeliveredX", 0.0))
        tr_mult = float(row.get("TradedX", 0.0))
        deliv_ratio = float(row.get("Delivery%", 0.0))
        price_chg = float(row.get("PriceChange", 0.0))

        if dv_mult >= ACCUM_MIN_DELIV_MULT and deliv_ratio >= ACCUM_MIN_DELIV_RATIO and (-ACCUM_MAX_PRICE_CHANGE <= price_chg <= ACCUM_MAX_PRICE_CHANGE):
            signals["Accumulation"].add(stock)

        if price_chg >= MOM_MIN_PRICE_CHANGE and tr_mult >= MOM_MIN_VOL_MULT and deliv_ratio >= MOM_MIN_DELIV_RATIO:
            signals["Momentum"].add(stock)

        if price_chg >= OVRB_MIN_PRICE_INCR and tr_mult >= OVRB_MIN_VOL_MULT and deliv_ratio <= OVRB_MAX_DELIV_RATIO:
            signals["Overbought"].add(stock)

        if price_chg <= OVSD_MIN_PRICE_DROP and tr_mult >= OVSD_MIN_VOL_MULT and deliv_ratio <= OVSD_MAX_DELIV_RATIO:
            signals["Oversold"].add(stock)

    return signals


# -----------------------------
# Tracker lifecycle (FIXED dtypes)
# -----------------------------

def init_tracker() -> pd.DataFrame:
    """Initialize lifecycle tracker with stable dtypes.

    This prevents pandas from inferring float dtype for string columns when first rows are all NaN,
    which caused errors like: Invalid value 'Exhausted' for dtype 'float64'.
    """
    tracker = pd.DataFrame({
        "category": pd.Series(dtype="string"),
        "first_date": pd.Series(dtype="datetime64[ns]"),
        "last_date": pd.Series(dtype="datetime64[ns]"),
        "days_active": pd.Series(dtype="Int64"),
        "status": pd.Series(dtype="string"),
        "last_flag": pd.Series(dtype="string"),
        "delv_mult": pd.Series(dtype="float64"),
        "trade_mult": pd.Series(dtype="float64"),
        "delv_pct": pd.Series(dtype="float64"),
        "price_chg": pd.Series(dtype="float64"),
    })
    tracker.index = pd.Index([], name="Stock")
    return tracker


def update_tracker(tracker: pd.DataFrame,
                   today: dt_date,
                   daily_signals: Dict[str, set],
                   metrics: pd.DataFrame) -> pd.DataFrame:
    """Update signal lifecycle tracker for a given date."""

    # Normalize 'today' to pandas Timestamp for datetime columns
    today_ts = pd.to_datetime(today)

    # Populate latest metrics for all stocks present in today's file
    if metrics is not None and not metrics.empty and "Stock" in metrics.columns:
        idx_df = metrics.set_index("Stock")
        for stock, row in idx_df.iterrows():
            if pd.isna(stock) or str(stock).strip() == "" or str(stock).lower() == "nan":
                continue

            if stock not in tracker.index:
                # Add a new row with correct dtypes
                tracker.loc[stock, :] = {
                    "category": pd.NA,
                    "first_date": pd.NaT,
                    "last_date": pd.NaT,
                    "days_active": pd.NA,
                    "status": pd.NA,
                    "last_flag": pd.NA,
                    "delv_mult": np.nan,
                    "trade_mult": np.nan,
                    "delv_pct": np.nan,
                    "price_chg": np.nan,
                }

            tracker.at[stock, "delv_mult"] = float(pd.to_numeric(row.get("DeliveredX", 0.0), errors="coerce") or 0.0)
            tracker.at[stock, "trade_mult"] = float(pd.to_numeric(row.get("TradedX", 0.0), errors="coerce") or 0.0)
            tracker.at[stock, "delv_pct"] = float(pd.to_numeric(row.get("Delivery%", 0.0), errors="coerce") or 0.0)
            tracker.at[stock, "price_chg"] = float(pd.to_numeric(row.get("PriceChange", 0.0), errors="coerce") or 0.0)

    # Update signaled stocks
    for category, stocks in (daily_signals or {}).items():
        for stock in stocks:
            if stock not in tracker.index:
                tracker.loc[stock, :] = {
                    "category": pd.NA,
                    "first_date": pd.NaT,
                    "last_date": pd.NaT,
                    "days_active": pd.NA,
                    "status": pd.NA,
                    "last_flag": pd.NA,
                    "delv_mult": np.nan,
                    "trade_mult": np.nan,
                    "delv_pct": np.nan,
                    "price_chg": np.nan,
                }

            prev_cat = tracker.at[stock, "category"]
            prev_cat = None if pd.isna(prev_cat) else str(prev_cat)

            # Mark previous category as exhausted if changed
            if prev_cat and prev_cat != category:
                tracker.at[stock, "status"] = "Exhausted"

            tracker.at[stock, "category"] = category

            if pd.isna(tracker.at[stock, "first_date"]):
                tracker.at[stock, "first_date"] = today_ts
                tracker.at[stock, "days_active"] = 1
            else:
                cur_days = tracker.at[stock, "days_active"]
                cur_days = int(cur_days) if not pd.isna(cur_days) else 0
                tracker.at[stock, "days_active"] = (cur_days + 1) if prev_cat == category else 1

            tracker.at[stock, "last_date"] = today_ts
            tracker.at[stock, "status"] = "Active"

            if prev_cat == "Accumulation" and category == "Momentum":
                tracker.at[stock, "last_flag"] = "Breakout"
            elif prev_cat and prev_cat == category:
                tracker.at[stock, "last_flag"] = "Continuation"
            else:
                tracker.at[stock, "last_flag"] = "New"

    # Mark previously active but not present today as Exhausted/Resolved
    active_today = set().union(*daily_signals.values()) if daily_signals else set()
    prev_active = tracker[(tracker["status"] == "Active") & (tracker["last_date"] != today_ts)]

    for stock in prev_active.index:
        if stock not in active_today:
            prev_cat = tracker.at[stock, "category"]
            prev_cat = None if pd.isna(prev_cat) else str(prev_cat)
            tracker.at[stock, "status"] = "Exhausted" if prev_cat in ["Accumulation", "Momentum"] else "Resolved"

    return tracker


# -----------------------------
# File discovery / date parsing
# -----------------------------

def parse_date_from_filename(name: str) -> Optional[dt_date]:
    """Extract date from filename. Supports:
      - 23-Apr-2026
      - 2026-04-23
      - 23-04-2026
    """
    m = re.search(r"(\d{1,2}-[A-Za-z]{3}-\d{4})", name)
    if m:
        try:
            return pd.to_datetime(m.group(1), format="%d-%b-%Y").date()
        except Exception:
            pass

    m = re.search(r"(\d{4}-\d{2}-\d{2})", name)
    if m:
        try:
            return pd.to_datetime(m.group(1), format="%Y-%m-%d").date()
        except Exception:
            pass

    m = re.search(r"(\d{2}-\d{2}-\d{4})", name)
    if m:
        try:
            return pd.to_datetime(m.group(1), format="%d-%m-%Y").date()
        except Exception:
            pass

    return None


# -----------------------------
# Pipeline
# -----------------------------

def process_data_files(folder_path: str | Path,
                       *,
                       pattern: str = DEFAULT_PATTERN,
                       verbose: bool = False) -> Tuple[Dict[dt_date, Dict[str, pd.DataFrame]], pd.DataFrame]:
    folder = Path(folder_path)
    if not folder.exists():
        print(f"Error: Data folder '{folder_path}' not found.")
        return {}, init_tracker()

    files = list(folder.glob(pattern))
    if not files:
        print(f"Warning: No CSV files found in folder '{folder_path}' (pattern: {pattern}).")
        return {}, init_tracker()

    tmp: List[Tuple[dt_date, Path]] = []
    seen_dates = set()

    for f in files:
        d = parse_date_from_filename(f.name)
        if not d:
            if verbose:
                print(f"[process] Skipping '{f.name}' (no date detected).")
            continue
        if d in seen_dates:
            if verbose:
                print(f"[process] Duplicate date {d} -> '{f.name}' skipped.")
            continue
        seen_dates.add(d)
        tmp.append((d, f))

    tmp.sort(key=lambda x: x[0])

    tracker = init_tracker()
    daily_outputs: Dict[dt_date, Dict[str, pd.DataFrame]] = {}
    history: Dict[str, Dict[str, List[float]]] = {}

    for file_date, f in tmp:
        try:
            raw = read_csv_robust(f, verbose=verbose)
        except Exception as e:
            print(f"Error: Failed to read '{f.name}' ({e}). Skipping.")
            continue

        try:
            df = normalize_report_schema(raw)
        except Exception as e:
            print(f"Error: Failed to normalize '{f.name}' ({e}). Skipping.")
            continue

        if "Stock" not in df.columns:
            print(f"Error: '{f.name}' missing Stock/Symbol column after normalization. Skipping.")
            continue

        try:
            df = augment_with_history_multipliers(df, history=history, window=BASELINE_WINDOW_DAYS)
        except Exception as e:
            print(f"Warning: Rolling multipliers failed for '{f.name}' ({e}). Proceeding.")

        for col in ["DeliveredX", "TradedX", "Delivery%", "PriceChange"]:
            if col not in df.columns:
                df[col] = 0.0

        try:
            daily_signals = classify_signals(df)
        except Exception as e:
            print(f"Error: Failed to classify signals in '{f.name}' ({e}). Skipping.")
            continue

        try:
            tracker = update_tracker(tracker, file_date, daily_signals, metrics=df)
        except Exception as e:
            print(f"Error: Updating tracker failed on {file_date} ({e}). Continuing.")
            continue

        today_ts = pd.to_datetime(file_date)
        today_active = tracker[(tracker["last_date"] == today_ts) & (tracker["status"] == "Active")].copy()
        tables: Dict[str, pd.DataFrame] = {}

        action_map = {
            "Accumulation": "Consider entry",
            "Momentum": "Momentum up – hold/add",
            "Overbought": "Overextended – avoid/trim",
            "Oversold": "Oversold – watch rebound",
        }

        for cat in ["Accumulation", "Momentum", "Overbought", "Oversold"]:
            cat_df = today_active[today_active["category"] == cat].copy()
            if cat_df.empty:
                continue

            cat_df = cat_df.reset_index()
            cat_df["Status vs Prev Day"] = cat_df["last_flag"].replace({"Continuation": "Cont’d"})
            cat_df["Action Bias"] = cat_df["category"].map(action_map)

            cat_df["Delv×Avg"] = pd.to_numeric(cat_df["delv_mult"], errors="coerce").fillna(0.0).round(2)
            cat_df["Trad×Avg"] = pd.to_numeric(cat_df["trade_mult"], errors="coerce").fillna(0.0).round(2)
            cat_df["Delivery %"] = (pd.to_numeric(cat_df["delv_pct"], errors="coerce").fillna(0.0) * 100).round().astype(int).astype(str) + "%"
            cat_df["Price Chg"] = (pd.to_numeric(cat_df["price_chg"], errors="coerce").fillna(0.0) * 100).round(2).astype(str) + "%"

            tables[cat] = (
                cat_df[["Stock", "Delv×Avg", "Trad×Avg", "Delivery %", "Price Chg", "Status vs Prev Day", "Action Bias"]]
                .sort_values("Stock")
                .reset_index(drop=True)
            )

        daily_outputs[file_date] = tables

        counts = [f"{cat}: {len(tables.get(cat, pd.DataFrame()))}" for cat in ["Accumulation", "Momentum", "Overbought", "Oversold"] if cat in tables]
        print(f"Processed {file_date} – {'; '.join(counts) if counts else 'no signals found'}")

    return daily_outputs, tracker


# -----------------------------
# PDF Export
# -----------------------------

def export_reports(daily_outputs: Dict[dt_date, Dict[str, pd.DataFrame]],
                   output_folder: str | Path,
                   *,
                   verbose: bool = False) -> None:
    out_dir = Path(output_folder)
    out_dir.mkdir(exist_ok=True, parents=True)
    styles = getSampleStyleSheet()

    for d, tables in daily_outputs.items():
        report_file = out_dir / f"SignalReport_{d}.pdf"
        try:
            doc = SimpleDocTemplate(str(report_file), pagesize=LETTER)
            story = [Paragraph(f"Signal Report – {d}", styles["Heading1"]), Spacer(1, 10)]

            summary_parts = []
            for cat in ["Accumulation", "Momentum", "Overbought", "Oversold"]:
                if cat in tables:
                    summary_parts.append(f"{cat}: {len(tables[cat])}")
            if summary_parts:
                story.append(Paragraph("Summary: " + " | ".join(summary_parts), styles["Normal"]))
                story.append(Spacer(1, 10))

            for cat in ["Accumulation", "Momentum", "Overbought", "Oversold"]:
                if cat not in tables:
                    continue

                df = tables[cat]
                story.append(Paragraph(cat, styles["Heading2"]))
                story.append(Spacer(1, 6))

                data = [list(df.columns)] + df.astype(str).values.tolist()
                tbl = Table(data, repeatRows=1)

                tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, 0), 9),
                    ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.lightgrey]),
                    ("FONTSIZE", (0, 1), (-1, -1), 8),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]))

                story.append(tbl)
                story.append(Spacer(1, 12))

            doc.build(story)
            if verbose:
                print(f"[export] Created {report_file}")
        except Exception as e:
            print(f"Error: Failed to create report {report_file.name} ({e}). Continuing.")


def export_tracker_csv(tracker: pd.DataFrame, output_folder: str | Path) -> Optional[Path]:
    out_dir = Path(output_folder)
    out_dir.mkdir(exist_ok=True, parents=True)
    out_file = out_dir / "signal_tracker_lifecycle.csv"
    try:
        tracker.to_csv(out_file, index=True)
        return out_file
    except Exception:
        return None


# -----------------------------
# Main
# -----------------------------

def main():
    parser = argparse.ArgumentParser(description="Signal Tracker – Higher Trade and Delivery Quantity")
    parser.add_argument("--data-folder", default="daily_data", help="Folder containing daily CSV exports")
    parser.add_argument("--output-folder", default="reports", help="Folder to write PDF reports")
    parser.add_argument("--pattern", default=DEFAULT_PATTERN, help="Filename glob pattern")
    parser.add_argument("--save-tracker", action="store_true", help="Export lifecycle tracker CSV for audit")
    parser.add_argument("--verbose", action="store_true", help="Verbose logging")
    args = parser.parse_args()

    daily_outputs, tracker = process_data_files(args.data_folder, pattern=args.pattern, verbose=args.verbose)

    if daily_outputs:
        export_reports(daily_outputs, args.output_folder, verbose=args.verbose)
        if args.save_tracker:
            out = export_tracker_csv(tracker, args.output_folder)
            if out:
                print(f"Tracker exported: {out}")
        print("✅ Processing complete.")
    else:
        print("No reports generated (check logs above for issues).")


if __name__ == "__main__":
    main()
