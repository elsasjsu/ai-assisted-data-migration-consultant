"""Load the legacy extracts exactly as delivered and check them against the manifest."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
VALUE_MAP_DIR = PROJECT_ROOT / "config" / "value_maps"

# Short names used in SQL, mapped to extract file names.
EXTRACTS = {
    "csks": "CSKS_cost_centers",
    "cskb": "CSKB_cost_elements",
    "skb1": "SKB1_gl_accounts",
    "kna1": "KNA1_customers",
    "knb1": "KNB1_customer_company_codes",
    "lfa1": "LFA1_vendors",
    "lfb1": "LFB1_vendor_company_codes",
    "proj": "PROJ_projects",
    "prps": "PRPS_wbs_elements",
    "cobrb": "COBRB_settlement_rules",
    "bsid": "BSID_ar_open_items",
    "bsik": "BSIK_ap_open_items",
    "glbal": "GL_BALANCES_cutover",
}

# Business keys per extract (used for uniqueness checks and record keys).
KEYS = {
    "csks": ["KOKRS", "KOSTL"],
    "cskb": ["KOKRS", "KSTAR"],
    "skb1": ["BUKRS", "SAKNR"],
    "kna1": ["KUNNR"],
    "knb1": ["KUNNR", "BUKRS"],
    "lfa1": ["LIFNR"],
    "lfb1": ["LIFNR", "BUKRS"],
    "proj": ["PSPID"],
    "prps": ["POSID"],
    "cobrb": ["POSID", "LFDNR"],
    "bsid": ["BUKRS", "BELNR", "GJAHR", "BUZEI"],
    "bsik": ["BUKRS", "BELNR", "GJAHR", "BUZEI"],
    "glbal": ["RBUKRS", "RACCT", "RYEAR"],
}

NUMERIC_COLUMNS = {"WRBTR", "DMBTR", "PROZS", "HSLVT", "STUFE"}


def load_extracts(raw_dir: Path = RAW_DIR) -> dict[str, pd.DataFrame]:
    """Read every extract as text so leading zeros and blanks are kept as delivered."""
    tables = {}
    for short, name in EXTRACTS.items():
        df = pd.read_csv(raw_dir / f"{name}.csv", dtype=str, keep_default_na=False)
        for col in NUMERIC_COLUMNS & set(df.columns):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        tables[short] = df
    return tables


def load_value_maps(map_dir: Path = VALUE_MAP_DIR) -> dict[str, pd.DataFrame]:
    return {p.stem: pd.read_csv(p, dtype=str, keep_default_na=False)
            for p in sorted(map_dir.glob("*.csv"))}


def check_manifest(tables: dict[str, pd.DataFrame], raw_dir: Path = RAW_DIR) -> pd.DataFrame:
    """REQ-002: compare record counts in the manifest with the files received."""
    manifest = pd.read_csv(raw_dir / "extract_manifest.csv", dtype={"RECORD_COUNT": int})
    by_file = {f"{name}.csv": short for short, name in EXTRACTS.items()}
    rows = []
    for _, m in manifest.iterrows():
        short = by_file.get(m["FILE"])
        received = len(tables[short]) if short else None
        rows.append({
            "FILE": m["FILE"], "EXPECTED": m["RECORD_COUNT"], "RECEIVED": received,
            "COMPLETE": received == m["RECORD_COUNT"], "EXTRACTED_AT": m["EXTRACTED_AT"],
            "CUTOVER_DATE": m["CUTOVER_DATE"],
        })
    return pd.DataFrame(rows)
