"""What the mapping assistant may see: field names, SAP short texts, types and value shapes.

Record values never pass through this module. The profile already masks personal
data; this module also drops top values entirely and removes value shapes for
personal-data columns, so an error in the profile cannot leak a record into the
assistant's input (REQ-070, REQ-071).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config" / "mapping"
PROFILE_CSV = PROJECT_ROOT / "reports" / "profiling" / "field_profile.csv"


@dataclass(frozen=True)
class SourceField:
    table: str          # SAP table, e.g. BSID
    field: str          # SAP field, e.g. KUNNR
    description: str    # SAP short text, reviewed by the consultant
    kind: str           # number | text | date (from the profile)
    fill_rate: float
    distinct: int
    min_len: int | None
    max_len: int | None
    shapes: str         # value shapes only: 9 = digit, A = upper case, a = lower case
    pii: bool

    @property
    def key(self) -> str:
        return f"{self.table}.{self.field}"


@dataclass(frozen=True)
class TargetField:
    load_file: str
    field: str
    kind: str
    description: str

    @property
    def key(self) -> str:
        return f"{self.load_file}.{self.field}"


def _text(value) -> str:
    return "" if pd.isna(value) else str(value)


def _int(value) -> int | None:
    return None if pd.isna(value) or value == "" else int(value)


def load_dictionary(path: Path = CONFIG_DIR / "source_dictionary.csv") -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def load_targets(path: Path = CONFIG_DIR / "target_fields.csv") -> list[TargetField]:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return [TargetField(r.LOAD_FILE, r.TARGET_FIELD, r.KIND, r.DESCRIPTION)
            for r in df.itertuples()]


def load_answer_key(path: Path = CONFIG_DIR / "answer_key.csv") -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def build_sources(profile: pd.DataFrame, dictionary: pd.DataFrame) -> list[SourceField]:
    """Join the field profile with the reviewed SAP short texts; every dictionary row must exist."""
    described = {(r.TABLE, r.FIELD): r.DESCRIPTION for r in dictionary.itertuples()}
    sources, matched = [], set()
    for r in profile.itertuples():
        table = r.TABLE.split("_")[0]          # KNA1_customers -> KNA1
        key = (table, r.COLUMN)
        if key not in described:
            continue
        matched.add(key)
        pii = str(r.PII).lower() == "true"
        sources.append(SourceField(
            table=table, field=r.COLUMN, description=described[key],
            kind=_text(r.TYPE), fill_rate=float(r.FILL_RATE), distinct=int(r.DISTINCT),
            min_len=_int(r.MIN_LEN), max_len=_int(r.MAX_LEN),
            shapes="" if pii else _text(r.TOP_PATTERNS), pii=pii))
    missing = sorted(set(described) - matched)
    if missing:
        raise ValueError(f"dictionary fields not found in the profile: {missing}")
    return sources
