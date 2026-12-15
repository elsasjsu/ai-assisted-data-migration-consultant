"""Column-level profiling: completeness, distinct values, formats and ranges.

Personal data (names, e-mails, tax numbers, people) is never shown as values:
only counts, lengths and character patterns. The resulting profile is what the
AI assistant will later receive - metadata, not records (REQ-070, REQ-071).
"""

from __future__ import annotations

import re

import pandas as pd

PII_COLUMNS = {"NAME1", "SMTP_ADDR", "STCD1", "VERAK", "VERNR", "PSTLZ", "ORT01"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def pattern(value: str) -> str:
    """Character pattern: 9 = digit, A = upper-case letter, a = lower-case letter."""
    out = []
    for ch in value:
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("A" if ch.isupper() else "a")
        else:
            out.append(ch)
    return "".join(out)


def _top(series: pd.Series, n: int = 5) -> str:
    counts = series.value_counts().head(n)
    return "; ".join(f"{v} ({c})" for v, c in counts.items())


def profile_column(table: str, col: str, s: pd.Series) -> dict:
    rows = len(s)
    if pd.api.types.is_numeric_dtype(s):
        filled = s.dropna()
        kind = "number"
    else:
        text = s.astype(str)
        filled = text[text.str.strip() != ""]
        kind = "date" if len(filled) and filled.str.match(DATE_RE).all() else "text"

    result = {
        "TABLE": table, "COLUMN": col, "TYPE": kind, "ROWS": rows,
        "FILLED": len(filled), "FILL_RATE": round(len(filled) / rows, 4) if rows else 0.0,
        "DISTINCT": int(filled.nunique()), "PII": col in PII_COLUMNS,
        "MIN": "", "MAX": "", "MIN_LEN": "", "MAX_LEN": "", "TOP_VALUES": "",
        "TOP_PATTERNS": "",
    }
    if not len(filled):
        return result

    if kind == "number":
        result.update(MIN=round(float(filled.min()), 2), MAX=round(float(filled.max()), 2))
        if col not in PII_COLUMNS:
            result["TOP_VALUES"] = _top(filled)
        return result

    lengths = filled.str.len()
    result.update(MIN_LEN=int(lengths.min()), MAX_LEN=int(lengths.max()))
    if kind == "date":
        result.update(MIN=filled.min(), MAX=filled.max())
    if col in PII_COLUMNS:
        result["TOP_VALUES"] = "(masked - personal data)"
    else:
        result["TOP_VALUES"] = _top(filled)
    if lengths.max() <= 16 and col not in {"NAME1", "SMTP_ADDR", "VERAK", "VERNR", "ORT01"}:
        result["TOP_PATTERNS"] = _top(filled.map(pattern))
    return result


def profile_tables(tables: dict[str, pd.DataFrame], names: dict[str, str]) -> pd.DataFrame:
    rows = [profile_column(names[short], col, df[col])
            for short, df in tables.items() for col in df.columns]
    return pd.DataFrame(rows)
