"""Reconciliation checks RC-001 to RC-005 (functional spec, section 9).

Source = the raw ECC extracts (and the cleansed copies for field values).
Target = the load files. In a real project the target side would be read back
from S/4HANA after the load; here the load files stand in for the target.
"""

from __future__ import annotations

import pandas as pd

from src.load.load_files import item_key
from src.validation.readiness import DEPENDENCY, EXCLUDED, NOT_READY

AR_RECON, AP_RECON = "140000", "160000"
TOLERANCE = 0.005


def _signed(amount: pd.Series, dc: pd.Series) -> pd.Series:
    return amount.where(dc == "S", -amount)


def _result(ok: bool, warn: str = "Difference") -> str:
    return "PASS" if ok else warn.upper()


# --------------------------------------------------------------------------------------
# RC-001  Record counts: extracted = loaded + rejected + excluded + duplicates removed
# --------------------------------------------------------------------------------------
def rc001_counts(raw, status, files, changes) -> pd.DataFrame:
    removed = changes[changes["CHANGE"] == "REMOVED"].groupby("TABLE").size()
    plan = [
        ("Cost centers", len(raw["csks"]), "01_cost_centers", "CSKS"),
        ("Cost elements", len(raw["cskb"]), None, None),
        ("GL accounts", len(raw["skb1"]), "02_gl_accounts", None),
        ("Customers", len(raw["kna1"]), "03_bp_customers_general", "KNA1"),
        ("Vendors", len(raw["lfa1"]), "04_bp_vendors_general", "LFA1"),
        ("Projects", len(raw["proj"]), "05_projects", None),
        ("WBS elements", len(raw["prps"]), "06_wbs_elements", None),
        ("Settlement rules", len(raw["cobrb"]), "07_settlement_rules", None),
        ("AR open items", len(raw["bsid"]), "08_ar_open_items", None),
        ("AP open items", len(raw["bsik"]), "09_ap_open_items", None),
    ]
    rows = []
    for obj, extracted, file, table in plan:
        st = status[status["OBJECT"] == obj]
        rejected = int(st["STATUS"].isin([NOT_READY, DEPENDENCY]).sum())
        if obj in ("AR open items", "AP open items"):
            # Count rows: two extracted rows can share one (duplicate) document key (OI-006).
            src = raw["bsid" if obj.startswith("AR") else "bsik"]
            not_ready = set(st.loc[st["STATUS"].isin([NOT_READY, DEPENDENCY]), "RECORD_KEY"])
            rejected = int(item_key(src).isin(not_ready).sum())
        excluded = int((st["STATUS"] == EXCLUDED).sum())
        dups = int(removed.get(table, 0)) if table else 0
        if obj == "Cost elements":  # merged into GL accounts (S/4HANA)
            gl = files["02_gl_accounts"]
            loaded = len(set(gl.loc[gl["COST_ELEMENT_CATEGORY"] != "", "GL_ACCOUNT"]))
        elif obj == "GL accounts":
            loaded = int((files[file]["SOURCE"] == "SKB1").sum())
        else:
            loaded = len(files[file])
        balance = extracted - loaded - rejected - excluded - dups
        rows.append({"OBJECT": obj, "EXTRACTED": extracted, "LOADED": loaded, "REJECTED": rejected,
                     "EXCLUDED": excluded, "DUPLICATES_REMOVED": dups, "UNEXPLAINED": balance,
                     "RESULT": _result(balance == 0)})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# RC-002  Keys: every loaded record and every reference resolves in the target
# --------------------------------------------------------------------------------------
def rc002_keys(files, xref) -> pd.DataFrame:
    bps = set(xref["BP_NUMBER"])
    cust = set(files["03_bp_customers_general"]["BP_NUMBER"])
    vend = set(files["04_bp_vendors_general"]["BP_NUMBER"])
    ccs = set(files["01_cost_centers"]["COST_CENTER"])
    projects = set(files["05_projects"]["PROJECT"])
    wbs = files["06_wbs_elements"]
    loaded_wbs = set(wbs["WBS_ELEMENT"])
    ar, ap = files["08_ar_open_items"], files["09_ap_open_items"]
    set_ = files["07_settlement_rules"]

    checks = [
        ("Cross-reference: one BP number per legacy account",
         len(xref), int(xref["LEGACY_ID"].duplicated().sum() + xref["BP_NUMBER"].duplicated().sum())),
        ("Every loaded customer/vendor has a cross-reference entry",
         len(cust) + len(vend), len((cust | vend) - bps)),
        ("Customer company code data points to a loaded BP",
         len(files["03_bp_customers_company_code"]),
         int((~files["03_bp_customers_company_code"]["BP_NUMBER"].isin(cust)).sum())),
        ("Vendor company code data points to a loaded BP",
         len(files["04_bp_vendors_company_code"]),
         int((~files["04_bp_vendors_company_code"]["BP_NUMBER"].isin(vend)).sum())),
        ("AR open items point to a loaded customer BP", len(ar), int((~ar["BP_NUMBER"].isin(cust)).sum())),
        ("AP open items point to a loaded vendor BP", len(ap), int((~ap["BP_NUMBER"].isin(vend)).sum())),
        ("WBS elements point to a loaded project", len(wbs), int((~wbs["PROJECT"].isin(projects)).sum())),
        ("WBS parents are loaded earlier in the file",
         len(wbs), int(sum(1 for i, (p, lvl) in enumerate(zip(wbs["PARENT_WBS"], wbs["LEVEL"]))
                           if p and p not in set(wbs["WBS_ELEMENT"].iloc[:i])))),
        ("WBS responsible cost centers are loaded", len(wbs),
         int((~wbs["RESPONSIBLE_COST_CENTER"].isin(ccs)).sum())),
        ("Settlement rules point to a loaded WBS element", len(set_),
         int((~set_["WBS_ELEMENT"].isin(loaded_wbs)).sum())),
        ("Settlement receivers are loaded cost centers", len(set_),
         int((~set_["RECEIVER_COST_CENTER"].isin(ccs)).sum())),
        ("Open-item document keys are unique", len(ar) + len(ap),
         int(ar["LEGACY_DOCUMENT"].duplicated().sum() + ap["LEGACY_DOCUMENT"].duplicated().sum())),
    ]
    return pd.DataFrame([{"CHECK": c, "RECORDS": n, "FAILURES": f, "RESULT": _result(f == 0)}
                         for c, n, f in checks])


# --------------------------------------------------------------------------------------
# RC-003  Field values: loaded values equal the cleansed source values (after mapping)
# --------------------------------------------------------------------------------------
def rc003_fields(cleansed, files, value_maps, sources=None) -> pd.DataFrame:
    """Compare loaded values with the source field the load was told to use (effective
    source: the approved mapping, or the declared default when there is none)."""
    from src.load.load_files import default_sources
    sources = default_sources() if sources is None else sources
    zterm = dict(zip(value_maps["payment_terms"]["LEGACY_ZTERM"], value_maps["payment_terms"]["TARGET_ZTERM"]))
    rows = []

    def src(file, t_col, default):
        return sources.get((file, t_col), default)

    def compare(obj, target, source, pairs, key_t, key_s):
        merged = target.merge(source, left_on=key_t, right_on=key_s, how="left", suffixes=("", "_SRC"))
        for t_col, s_col, fn in pairs:
            src_col = merged[s_col].map(fn) if fn else merged[s_col]
            diff = (merged[t_col].astype(str) != src_col.astype(str)).sum()
            rows.append({"OBJECT": obj, "FIELD": f"{t_col} <- {s_col}", "RECORDS": len(merged),
                         "MISMATCHES": int(diff), "RESULT": _result(diff == 0)})

    for obj, file, table, legacy, col in (("Customers", "03_bp_customers_general", "kna1", "LEGACY_CUSTOMER", "KUNNR"),
                                          ("Vendors", "04_bp_vendors_general", "lfa1", "LEGACY_VENDOR", "LIFNR")):
        pairs = [("NAME", src(file, "NAME", "NAME1"), None), ("COUNTRY", src(file, "COUNTRY", "LAND1"), None),
                 ("POSTAL_CODE", src(file, "POSTAL_CODE", "PSTLZ"), None),
                 ("EMAIL", src(file, "EMAIL", "SMTP_ADDR"), None)]
        compare(obj, files[file], cleansed[table].drop_duplicates(col), pairs, legacy, col)
    for obj, file, table, legacy, col in (
            ("Customers - company code", "03_bp_customers_company_code", "knb1", "LEGACY_CUSTOMER", "KUNNR"),
            ("Vendors - company code", "04_bp_vendors_company_code", "lfb1", "LEGACY_VENDOR", "LIFNR")):
        src_df = cleansed[table].assign(_K=lambda d: d[col] + "/" + d["BUKRS"])
        tgt = files[file].assign(_K=lambda d: d[legacy] + "/" + d["COMPANY_CODE"])
        pairs = [("PAYMENT_TERMS", "ZTERM", lambda z: zterm.get(z, "") if z else ""),
                 ("RECON_ACCOUNT", src(file, "RECON_ACCOUNT", "AKONT"), None)]
        compare(obj, tgt, src_df, pairs, "_K", "_K")
    for obj, file, table in (("AR open items", "08_ar_open_items", "bsid"),
                             ("AP open items", "09_ap_open_items", "bsik")):
        src_df = cleansed[table].assign(_K=item_key(cleansed[table]))
        pairs = [("AMOUNT_DOC_CURRENCY", src(file, "AMOUNT_DOC_CURRENCY", "WRBTR"), None),
                 ("AMOUNT_LOCAL_CURRENCY", src(file, "AMOUNT_LOCAL_CURRENCY", "DMBTR"), None),
                 ("DOCUMENT_CURRENCY", src(file, "DOCUMENT_CURRENCY", "WAERS"), None),
                 ("DEBIT_CREDIT", src(file, "DEBIT_CREDIT", "SHKZG"), None),
                 ("DOCUMENT_DATE", src(file, "DOCUMENT_DATE", "BLDAT"), None)]
        compare(obj, files[file], src_df, pairs, "LEGACY_DOCUMENT", "_K")
    f = "01_cost_centers"
    compare("Cost centers", files[f], cleansed["csks"].drop_duplicates("KOSTL"),
            [("PROFIT_CENTER", src(f, "PROFIT_CENTER", "PRCTR"), None),
             ("COMPANY_CODE", src(f, "COMPANY_CODE", "BUKRS"), None)], "COST_CENTER", "KOSTL")
    f = "06_wbs_elements"
    compare("WBS elements", files[f], cleansed["prps"],
            [("RESPONSIBLE_COST_CENTER", src(f, "RESPONSIBLE_COST_CENTER", "FKSTL"), None),
             ("COMPANY_CODE", src(f, "COMPANY_CODE", "PBUKR"), None)],
            "WBS_ELEMENT", "POSID")
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# RC-004  Financial: loaded AR/AP totals vs GL reconciliation accounts per company code
# --------------------------------------------------------------------------------------
def rc004_financial(raw, files) -> pd.DataFrame:
    gl = raw["glbal"].set_index(["RBUKRS", "RACCT"])["HSLVT"]
    rows = []
    for ledger, table, file, account in (("AR", "bsid", "08_ar_open_items", AR_RECON),
                                         ("AP", "bsik", "09_ap_open_items", AP_RECON)):
        src, tgt = raw[table], files[file]
        src_tot = _signed(src["DMBTR"], src["SHKZG"]).groupby(src["BUKRS"]).sum()
        tgt_tot = _signed(tgt["AMOUNT_LOCAL_CURRENCY"], tgt["DEBIT_CREDIT"]).groupby(tgt["COMPANY_CODE"]).sum()
        currency = raw["glbal"].drop_duplicates("RBUKRS").set_index("RBUKRS")["RTCUR"]
        for bukrs in sorted(src_tot.index):
            g = round(float(gl.get((bukrs, account), 0.0)), 2)
            s = round(float(src_tot.get(bukrs, 0.0)), 2)
            t = round(float(tgt_tot.get(bukrs, 0.0)), 2)
            rows.append({
                "COMPANY_CODE": bukrs, "LEDGER": ledger, "RECON_ACCOUNT": account,
                "CURRENCY": currency.get(bukrs, ""), "GL_BALANCE": g, "EXTRACTED_ITEMS": s,
                "LOADED_ITEMS": t, "NOT_LOADED": round(s - t, 2), "GL_VS_SUBLEDGER": round(g - s, 2),
                "DIFFERENCE": round(g - t, 2),
                "RESULT": "PASS" if abs(g - t) < TOLERANCE else (
                    "EXPLAINED BY REJECTED ITEMS" if abs(g - s) < TOLERANCE else "UNEXPLAINED DIFFERENCE"),
            })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# RC-005  Migration clearing account after the open-item and GL balance loads
# --------------------------------------------------------------------------------------
def rc005_clearing(raw, files) -> pd.DataFrame:
    """Simulated clearing balance per company code.

    Open items post receivable/payable against 199999. GL balances of all other
    accounts are migrated against 199999 in the GL balance load (outside these
    load files; simulated here). If everything is complete, 199999 ends at zero.
    """
    gl = raw["glbal"]
    rows = []
    for bukrs, g in gl.groupby("RBUKRS"):
        loaded = 0.0
        for file in ("08_ar_open_items", "09_ap_open_items"):
            f = files[file][files[file]["COMPANY_CODE"] == bukrs]
            loaded += _signed(f["AMOUNT_LOCAL_CURRENCY"], f["DEBIT_CREDIT"]).sum()
        other = g.loc[~g["RACCT"].isin([AR_RECON, AP_RECON]), "HSLVT"].sum()
        recon = g.loc[g["RACCT"].isin([AR_RECON, AP_RECON]), "HSLVT"].sum()
        clearing = round(-(loaded + other), 2)
        # clearing = (recon accounts - loaded open items) - trial balance net
        rows.append({"COMPANY_CODE": bukrs, "CURRENCY": g["RTCUR"].iloc[0],
                     "FROM_OPEN_ITEMS": round(-loaded, 2), "FROM_GL_BALANCES": round(-other, 2),
                     "CLEARING_BALANCE": clearing,
                     "DUE_TO_OPEN_ITEMS_NOT_LOADED": round(recon - loaded, 2),
                     "DUE_TO_TRIAL_BALANCE_GAP": round(-g["HSLVT"].sum(), 2),
                     "RESULT": _result(abs(clearing) < TOLERANCE, "Not zero")})
    return pd.DataFrame(rows)
