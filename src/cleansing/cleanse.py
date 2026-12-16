"""Apply the AUTO-FIX rules from the functional spec and log every change.

The raw extracts are never changed (REQ-004). Cleansed copies are returned in
memory, and every change is logged with its rule ID, the record key, and the
value before and after, so the business can see exactly what was corrected.

Auto-fix rules (docs/02_functional_spec.md):
    CC-001  drop exact duplicate cost center rows
    BP-001  drop exact duplicate customer/vendor rows
    BP-009  trim leading/trailing spaces and collapse repeated spaces in names (TR-001)
    GL-003  fill a missing GL account description from the chart of accounts
    OI-004  default a missing baseline date to the document date (TR-005)
"""

from __future__ import annotations

import pandas as pd

CHANGE_COLUMNS = ["RULE_ID", "TABLE", "RECORD_KEY", "FIELD", "BEFORE", "AFTER", "CHANGE"]


class ChangeLog:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, rule, table, key, field, before, after, change="UPDATED") -> None:
        self.rows.append({"RULE_ID": rule, "TABLE": table, "RECORD_KEY": key, "FIELD": field,
                          "BEFORE": before, "AFTER": after, "CHANGE": change})

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=CHANGE_COLUMNS)


def _drop_exact_duplicates(df, table, key_col, rule, log) -> pd.DataFrame:
    dup = df.duplicated(keep="first")
    for key in df.loc[dup, key_col]:
        log.add(rule, table, key, "(row)", "duplicate row", "removed", "REMOVED")
    return df[~dup].reset_index(drop=True)


def _clean_text(value: str) -> str:
    return " ".join(value.split())


def _trim_names(df, table, key_col, log) -> pd.DataFrame:
    df = df.copy()
    cleaned = df["NAME1"].map(_clean_text)
    changed = cleaned != df["NAME1"]
    for key, before, after in zip(df.loc[changed, key_col], df.loc[changed, "NAME1"],
                                  cleaned[changed]):
        log.add("BP-009", table, key, "NAME1", before, after)
    df["NAME1"] = cleaned
    return df


def _fill_gl_descriptions(skb1, log) -> pd.DataFrame:
    skb1 = skb1.copy()
    texts = (skb1[skb1["TXT50"] != ""].drop_duplicates("SAKNR").set_index("SAKNR")["TXT50"])
    for i in skb1.index[skb1["TXT50"] == ""]:
        saknr = skb1.at[i, "SAKNR"]
        if saknr in texts.index:
            skb1.at[i, "TXT50"] = texts[saknr]
            log.add("GL-003", "SKB1", f"{skb1.at[i, 'BUKRS']}/{saknr}", "TXT50", "",
                    texts[saknr])
    return skb1


def _default_baseline_date(items, table, log) -> pd.DataFrame:
    items = items.copy()
    for i in items.index[(items["ZFBDT"] == "") & (items["BLDAT"] != "")]:
        key = f"{items.at[i, 'BUKRS']}/{items.at[i, 'BELNR']}/{items.at[i, 'GJAHR']}/{items.at[i, 'BUZEI']}"
        items.at[i, "ZFBDT"] = items.at[i, "BLDAT"]
        log.add("OI-004", table, key, "ZFBDT", "", items.at[i, "BLDAT"])
    return items


def cleanse(tables: dict[str, pd.DataFrame]) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """Return (cleansed copies of the extracts, change log)."""
    log = ChangeLog()
    out = {name: df.copy() for name, df in tables.items()}

    out["csks"] = _drop_exact_duplicates(out["csks"], "CSKS", "KOSTL", "CC-001", log)
    out["kna1"] = _drop_exact_duplicates(out["kna1"], "KNA1", "KUNNR", "BP-001", log)
    out["lfa1"] = _drop_exact_duplicates(out["lfa1"], "LFA1", "LIFNR", "BP-001", log)
    out["kna1"] = _trim_names(out["kna1"], "KNA1", "KUNNR", log)
    out["lfa1"] = _trim_names(out["lfa1"], "LFA1", "LIFNR", log)
    out["skb1"] = _fill_gl_descriptions(out["skb1"], log)
    out["bsid"] = _default_baseline_date(out["bsid"], "BSID", log)
    out["bsik"] = _default_baseline_date(out["bsik"], "BSIK", log)
    return out, log.frame()
