"""Build Migration Cockpit-style load files from the cleansed, validated data.

Only records with status READY or READY WITH ISSUES are loaded. Everything else
is listed in rejected_records.csv (not ready) or was already excluded by the
selection rules. Files are numbered in load order (functional spec, section 3).

Transformations applied (spec section 8):
    TR-003  legacy customer/vendor numbers -> new Business Partner numbers (cross-reference)
    TR-004  value maps: payment terms, account group -> BP grouping/roles, project profile
    S/4HANA: cost elements become GL accounts (primary -> type P, secondary -> type S)
    Open items are posted with posting date = cutover date against the migration
    clearing account 199999 (REQ-013); the original document date is kept.
"""

from __future__ import annotations

import pandas as pd

from src.validation.readiness import ISSUES, READY

CUTOVER = "2026-12-31"
CLEARING_ACCOUNT = "199999"
BP_NUMBER_START = 1000000001
LOADABLE = {READY, ISSUES}

# Load sequence: (sequence, file name, object, depends on)
SEQUENCE = [
    (1, "01_cost_centers", "Cost centers", "Company codes, profit centers (configuration)"),
    (2, "02_gl_accounts", "GL accounts (incl. former cost elements)", "Chart of accounts"),
    (3, "03_bp_customers_general", "Customers", "GL accounts"),
    (4, "03_bp_customers_company_code", "Customers - company code data", "Customers"),
    (5, "04_bp_vendors_general", "Vendors", "GL accounts"),
    (6, "04_bp_vendors_company_code", "Vendors - company code data", "Vendors"),
    (7, "05_projects", "Projects", "Project profiles (configuration)"),
    (8, "06_wbs_elements", "WBS elements", "Projects, cost centers"),
    (9, "07_settlement_rules", "Settlement rules", "WBS elements, cost centers"),
    (10, "08_ar_open_items", "AR open items", "Customers, GL accounts"),
    (11, "09_ap_open_items", "AP open items", "Vendors, GL accounts"),
]


def item_key(df: pd.DataFrame) -> pd.Series:
    return df["BUKRS"] + "/" + df["BELNR"] + "/" + df["GJAHR"] + "/" + df["BUZEI"]


def _loadable(status: pd.DataFrame, obj: str) -> set[str]:
    s = status[status["OBJECT"] == obj]
    return set(s.loc[s["STATUS"].isin(LOADABLE), "RECORD_KEY"])


def build_xref(tables, status) -> pd.DataFrame:
    """REQ-012: one new BP number per loaded customer and vendor."""
    rows, number = [], BP_NUMBER_START
    for obj, table, col in (("Customer", "kna1", "KUNNR"), ("Vendor", "lfa1", "LIFNR")):
        loadable = _loadable(status, obj + "s")
        for legacy in sorted(set(tables[table][col]) & loadable):
            rows.append({"OBJECT": obj, "LEGACY_ID": legacy, "BP_NUMBER": str(number)})
            number += 1
    return pd.DataFrame(rows, columns=["OBJECT", "LEGACY_ID", "BP_NUMBER"])


def build_load_files(tables, status, value_maps) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame]:
    """Return (load files by name, cross-reference, rejected records)."""
    xref = build_xref(tables, status)
    bp_of = dict(zip(xref["LEGACY_ID"], xref["BP_NUMBER"]))
    zterm = dict(zip(value_maps["payment_terms"]["LEGACY_ZTERM"], value_maps["payment_terms"]["TARGET_ZTERM"]))
    groups = value_maps["account_groups"].set_index(["SOURCE_OBJECT", "LEGACY_GROUP"])
    profiles = dict(zip(value_maps["project_profiles"]["LEGACY_PROFL"], value_maps["project_profiles"]["TARGET_PROFL"]))
    files: dict[str, pd.DataFrame] = {}

    # 01 Cost centers
    ok = _loadable(status, "Cost centers")
    cc = tables["csks"][tables["csks"]["KOSTL"].isin(ok)]
    files["01_cost_centers"] = pd.DataFrame({
        "CONTROLLING_AREA": cc["KOKRS"], "COST_CENTER": cc["KOSTL"], "VALID_FROM": cc["DATAB"],
        "VALID_TO": cc["DATBI"], "COMPANY_CODE": cc["BUKRS"], "PROFIT_CENTER": cc["PRCTR"],
        "CATEGORY": cc["KOSAR"], "PERSON_RESPONSIBLE": cc["VERAK"], "NAME": cc["KTEXT"]})

    # 02 GL accounts: existing accounts + cost elements merged in (S/4HANA)
    ce = tables["cskb"]
    ce_ok = _loadable(status, "Cost elements")
    ce = ce[ce["KSTAR"].isin(ce_ok)]
    primary = dict(zip(ce.loc[ce["KATYP"].isin(["1", "11"]), "KSTAR"], ce.loc[ce["KATYP"].isin(["1", "11"]), "KATYP"]))
    gl = tables["skb1"]
    gl_ok = _loadable(status, "GL accounts")
    gl = gl[(gl["BUKRS"] + "/" + gl["SAKNR"]).isin(gl_ok)]
    gl_rows = pd.DataFrame({
        "CHART_OF_ACCOUNTS": gl["KTOPL"], "GL_ACCOUNT": gl["SAKNR"], "COMPANY_CODE": gl["BUKRS"],
        "DESCRIPTION": gl["TXT50"], "ACCOUNT_GROUP": gl["KTOKS"],
        "GL_ACCOUNT_TYPE": [("X" if b == "X" else "P" if s in primary else "N")
                            for b, s in zip(gl["XBILK"], gl["SAKNR"])],
        "COST_ELEMENT_CATEGORY": gl["SAKNR"].map(primary).fillna(""),
        "RECON_ACCOUNT_TYPE": gl["MITKZ"], "OPEN_ITEM_MANAGEMENT": gl["XOPVW"], "CURRENCY": gl["WAERS"],
        "SOURCE": "SKB1"})
    secondary = ce[~ce["KATYP"].isin(["1", "11"])]
    company_currency = gl.drop_duplicates("BUKRS").set_index("BUKRS")["WAERS"]
    sec_rows = pd.DataFrame([{
        "CHART_OF_ACCOUNTS": "CAIN", "GL_ACCOUNT": s["KSTAR"], "COMPANY_CODE": bukrs,
        "DESCRIPTION": s["KTEXT"], "ACCOUNT_GROUP": "SC", "GL_ACCOUNT_TYPE": "S",
        "COST_ELEMENT_CATEGORY": s["KATYP"], "RECON_ACCOUNT_TYPE": "", "OPEN_ITEM_MANAGEMENT": "",
        "CURRENCY": cur, "SOURCE": "CSKB (secondary cost element)"}
        for _, s in secondary.iterrows() for bukrs, cur in company_currency.items()])
    files["02_gl_accounts"] = pd.concat([gl_rows, sec_rows], ignore_index=True)

    # 03 / 04 Business partners
    for obj, table, ctable, col, prefix in (("Customer", "kna1", "knb1", "KUNNR", "03_bp_customers"),
                                            ("Vendor", "lfa1", "lfb1", "LIFNR", "04_bp_vendors")):
        gen = tables[table][tables[table][col].isin(bp_of)]
        group_col = "KTOKD" if obj == "Customer" else "KTOKK"
        general = pd.DataFrame({
            "BP_NUMBER": gen[col].map(bp_of), f"LEGACY_{obj.upper()}": gen[col],
            "BP_GROUPING": [groups.at[(obj, g), "BP_GROUPING"] for g in gen[group_col]],
            "BP_ROLES": [groups.at[(obj, g), "BP_ROLES"] for g in gen[group_col]],
            "NAME": gen["NAME1"], "COUNTRY": gen["LAND1"], "POSTAL_CODE": gen["PSTLZ"],
            "CITY": gen["ORT01"], "EMAIL": gen["SMTP_ADDR"], "POSTING_BLOCK": gen["SPERR"],
            "DELETION_FLAG_REVIEW": gen["LOEVM"]})
        if obj == "Vendor":
            general.insert(9, "TAX_NUMBER", gen["STCD1"])
        files[f"{prefix}_general"] = general
        comp = tables[ctable][tables[ctable][col].isin(bp_of)]
        files[f"{prefix}_company_code"] = pd.DataFrame({
            "BP_NUMBER": comp[col].map(bp_of), f"LEGACY_{obj.upper()}": comp[col],
            "COMPANY_CODE": comp["BUKRS"], "RECON_ACCOUNT": comp["AKONT"],
            "PAYMENT_TERMS": comp["ZTERM"].map(lambda z: zterm.get(z, "") if z else "")})

    # 05 Projects
    ok = _loadable(status, "Projects")
    pr = tables["proj"][tables["proj"]["PSPID"].isin(ok)]
    files["05_projects"] = pd.DataFrame({
        "PROJECT": pr["PSPID"], "DESCRIPTION": pr["POST1"], "COMPANY_CODE": pr["VBUKR"],
        "PROJECT_PROFILE": pr["PROFL"].map(profiles), "PERSON_RESPONSIBLE": pr["VERNR"],
        "START_DATE": pr["PLFAZ"], "FINISH_DATE": pr["PLSEZ"]})

    # 06 WBS elements, parents before children
    ok = _loadable(status, "WBS elements")
    w = tables["prps"][tables["prps"]["POSID"].isin(ok)].sort_values(["STUFE", "POSID"])
    files["06_wbs_elements"] = pd.DataFrame({
        "WBS_ELEMENT": w["POSID"], "PROJECT": w["PSPHI"], "DESCRIPTION": w["POST1"],
        "LEVEL": w["STUFE"].astype(int), "PARENT_WBS": w["PARENT"], "COMPANY_CODE": w["PBUKR"],
        "PROFIT_CENTER": w["PRCTR"], "RESPONSIBLE_COST_CENTER": w["FKSTL"],
        "PLANNING_ELEMENT": w["PLAKZ"], "ACCOUNT_ASSIGNMENT": w["BELKZ"], "BILLING_ELEMENT": w["FAKKZ"]})

    # 07 Settlement rules
    ok = _loadable(status, "Settlement rules")
    s = tables["cobrb"]
    s = s[(s["POSID"] + "/" + s["LFDNR"]).isin(ok)]
    files["07_settlement_rules"] = pd.DataFrame({
        "WBS_ELEMENT": s["POSID"], "SEQUENCE": s["LFDNR"], "RECEIVER_TYPE": "CTR",
        "RECEIVER_COST_CENTER": s["KOSTL"], "PERCENT": s["PROZS"], "SETTLEMENT_TYPE": s["PERBZ"]})

    # 08 / 09 Open items
    for name, table, col, obj in (("08_ar_open_items", "bsid", "KUNNR", "AR open items"),
                                  ("09_ap_open_items", "bsik", "LIFNR", "AP open items")):
        ok = _loadable(status, obj)
        it = tables[table][item_key(tables[table]).isin(ok)]
        legacy = "LEGACY_CUSTOMER" if col == "KUNNR" else "LEGACY_VENDOR"
        files[name] = pd.DataFrame({
            "COMPANY_CODE": it["BUKRS"], "BP_NUMBER": it[col].map(bp_of).fillna(""), legacy: it[col],
            "LEGACY_DOCUMENT": item_key(it), "DOCUMENT_DATE": it["BLDAT"], "POSTING_DATE": CUTOVER,
            "BASELINE_DATE": it["ZFBDT"], "PAYMENT_TERMS": it["ZTERM"].map(lambda z: zterm.get(z, "") if z else ""),
            "DOCUMENT_CURRENCY": it["WAERS"], "AMOUNT_DOC_CURRENCY": it["WRBTR"],
            "AMOUNT_LOCAL_CURRENCY": it["DMBTR"], "DEBIT_CREDIT": it["SHKZG"],
            "RECON_ACCOUNT": it["HKONT"], "OFFSET_ACCOUNT": CLEARING_ACCOUNT, "ITEM_TEXT": it["SGTXT"]})

    rejected = status[status["STATUS"].isin(["NOT READY", "NOT READY (DEPENDENCY)"])].copy()
    return files, xref, rejected.reset_index(drop=True)


def manifest(files: dict[str, pd.DataFrame]) -> pd.DataFrame:
    return pd.DataFrame([{"SEQUENCE": seq, "FILE": f"{name}.csv", "OBJECT": obj,
                          "RECORDS": len(files[name]), "DEPENDS_ON": dep}
                         for seq, name, obj, dep in SEQUENCE])
