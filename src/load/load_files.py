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

Copied columns read their value from the effective source field: the consultant's approved
mapping, or the declared default when there is none (see mapping_gate.py). Key columns always
use their fixed key field.
"""

from __future__ import annotations

import pandas as pd

from src.load.lineage import LINEAGE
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


def default_sources() -> dict[tuple[str, str], str]:
    """(load file, column) -> declared source field, for every copied column."""
    return {(f, c): src.split(".")[1] for f, c, src, how in LINEAGE if how == "copy"}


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


def build_load_files(tables, status, value_maps, sources=None):
    """Return (load files by name, cross-reference, rejected records)."""
    sources = default_sources() if sources is None else sources

    def copy(df: pd.DataFrame, file: str, column: str) -> pd.Series:
        return df[sources[(file, column)]]

    xref = build_xref(tables, status)
    bp_of = dict(zip(xref["LEGACY_ID"], xref["BP_NUMBER"]))
    zterm = dict(zip(value_maps["payment_terms"]["LEGACY_ZTERM"], value_maps["payment_terms"]["TARGET_ZTERM"]))
    groups = value_maps["account_groups"].set_index(["SOURCE_OBJECT", "LEGACY_GROUP"])
    profiles = dict(zip(value_maps["project_profiles"]["LEGACY_PROFL"], value_maps["project_profiles"]["TARGET_PROFL"]))
    files: dict[str, pd.DataFrame] = {}

    # 01 Cost centers
    F = "01_cost_centers"
    ok = _loadable(status, "Cost centers")
    cc = tables["csks"][tables["csks"]["KOSTL"].isin(ok)]
    files[F] = pd.DataFrame({
        "CONTROLLING_AREA": copy(cc, F, "CONTROLLING_AREA"), "COST_CENTER": copy(cc, F, "COST_CENTER"),
        "VALID_FROM": copy(cc, F, "VALID_FROM"), "VALID_TO": copy(cc, F, "VALID_TO"),
        "COMPANY_CODE": copy(cc, F, "COMPANY_CODE"), "PROFIT_CENTER": copy(cc, F, "PROFIT_CENTER"),
        "CATEGORY": copy(cc, F, "CATEGORY"), "PERSON_RESPONSIBLE": copy(cc, F, "PERSON_RESPONSIBLE"),
        "NAME": copy(cc, F, "NAME")})

    # 02 GL accounts: existing accounts + cost elements merged in (S/4HANA)
    F = "02_gl_accounts"
    ce = tables["cskb"]
    ce_ok = _loadable(status, "Cost elements")
    ce = ce[ce["KSTAR"].isin(ce_ok)]
    primary = dict(zip(ce.loc[ce["KATYP"].isin(["1", "11"]), "KSTAR"], ce.loc[ce["KATYP"].isin(["1", "11"]), "KATYP"]))
    gl = tables["skb1"]
    gl_ok = _loadable(status, "GL accounts")
    gl = gl[(gl["BUKRS"] + "/" + gl["SAKNR"]).isin(gl_ok)]
    gl_rows = pd.DataFrame({
        "CHART_OF_ACCOUNTS": copy(gl, F, "CHART_OF_ACCOUNTS"), "GL_ACCOUNT": copy(gl, F, "GL_ACCOUNT"),
        "COMPANY_CODE": copy(gl, F, "COMPANY_CODE"), "DESCRIPTION": copy(gl, F, "DESCRIPTION"),
        "ACCOUNT_GROUP": copy(gl, F, "ACCOUNT_GROUP"),
        "GL_ACCOUNT_TYPE": [("X" if b == "X" else "P" if s in primary else "N")
                            for b, s in zip(gl["XBILK"], gl["SAKNR"])],
        "COST_ELEMENT_CATEGORY": gl["SAKNR"].map(primary).fillna(""),
        "RECON_ACCOUNT_TYPE": copy(gl, F, "RECON_ACCOUNT_TYPE"),
        "OPEN_ITEM_MANAGEMENT": copy(gl, F, "OPEN_ITEM_MANAGEMENT"), "CURRENCY": copy(gl, F, "CURRENCY"),
        "SOURCE": "SKB1"})
    secondary = ce[~ce["KATYP"].isin(["1", "11"])]
    company_currency = gl.drop_duplicates("BUKRS").set_index("BUKRS")["WAERS"]
    sec_rows = pd.DataFrame([{
        "CHART_OF_ACCOUNTS": "CAIN", "GL_ACCOUNT": s["KSTAR"], "COMPANY_CODE": bukrs,
        "DESCRIPTION": s["KTEXT"], "ACCOUNT_GROUP": "SC", "GL_ACCOUNT_TYPE": "S",
        "COST_ELEMENT_CATEGORY": s["KATYP"], "RECON_ACCOUNT_TYPE": "", "OPEN_ITEM_MANAGEMENT": "",
        "CURRENCY": cur, "SOURCE": "CSKB (secondary cost element)"}
        for _, s in secondary.iterrows() for bukrs, cur in company_currency.items()])
    files[F] = pd.concat([gl_rows, sec_rows], ignore_index=True)

    # 03 / 04 Business partners
    for obj, table, ctable, key, prefix in (("Customer", "kna1", "knb1", "KUNNR", "03_bp_customers"),
                                            ("Vendor", "lfa1", "lfb1", "LIFNR", "04_bp_vendors")):
        F = f"{prefix}_general"
        legacy_col = f"LEGACY_{obj.upper()}"
        group_col = "KTOKD" if obj == "Customer" else "KTOKK"
        gen = tables[table][tables[table][key].isin(bp_of)]
        legacy = copy(gen, F, legacy_col)
        general = pd.DataFrame({
            "BP_NUMBER": legacy.map(bp_of), legacy_col: legacy,
            "BP_GROUPING": [groups.at[(obj, g), "BP_GROUPING"] for g in gen[group_col]],
            "BP_ROLES": [groups.at[(obj, g), "BP_ROLES"] for g in gen[group_col]],
            "NAME": copy(gen, F, "NAME"), "COUNTRY": copy(gen, F, "COUNTRY"),
            "POSTAL_CODE": copy(gen, F, "POSTAL_CODE"), "CITY": copy(gen, F, "CITY"),
            "EMAIL": copy(gen, F, "EMAIL"), "POSTING_BLOCK": copy(gen, F, "POSTING_BLOCK"),
            "DELETION_FLAG_REVIEW": copy(gen, F, "DELETION_FLAG_REVIEW")})
        if obj == "Vendor":
            general.insert(9, "TAX_NUMBER", copy(gen, F, "TAX_NUMBER"))
        files[F] = general

        F = f"{prefix}_company_code"
        comp = tables[ctable][tables[ctable][key].isin(bp_of)]
        legacy = copy(comp, F, legacy_col)
        files[F] = pd.DataFrame({
            "BP_NUMBER": legacy.map(bp_of), legacy_col: legacy,
            "COMPANY_CODE": copy(comp, F, "COMPANY_CODE"), "RECON_ACCOUNT": copy(comp, F, "RECON_ACCOUNT"),
            "PAYMENT_TERMS": comp["ZTERM"].map(lambda z: zterm.get(z, "") if z else "")})

    # 05 Projects
    F = "05_projects"
    ok = _loadable(status, "Projects")
    pr = tables["proj"][tables["proj"]["PSPID"].isin(ok)]
    files[F] = pd.DataFrame({
        "PROJECT": copy(pr, F, "PROJECT"), "DESCRIPTION": copy(pr, F, "DESCRIPTION"),
        "COMPANY_CODE": copy(pr, F, "COMPANY_CODE"), "PROJECT_PROFILE": pr["PROFL"].map(profiles),
        "PERSON_RESPONSIBLE": copy(pr, F, "PERSON_RESPONSIBLE"),
        "START_DATE": copy(pr, F, "START_DATE"), "FINISH_DATE": copy(pr, F, "FINISH_DATE")})

    # 06 WBS elements, parents before children
    F = "06_wbs_elements"
    ok = _loadable(status, "WBS elements")
    w = tables["prps"][tables["prps"]["POSID"].isin(ok)].sort_values(["STUFE", "POSID"])
    files[F] = pd.DataFrame({
        "WBS_ELEMENT": copy(w, F, "WBS_ELEMENT"), "PROJECT": copy(w, F, "PROJECT"),
        "DESCRIPTION": copy(w, F, "DESCRIPTION"), "LEVEL": copy(w, F, "LEVEL").astype(int),
        "PARENT_WBS": copy(w, F, "PARENT_WBS"), "COMPANY_CODE": copy(w, F, "COMPANY_CODE"),
        "PROFIT_CENTER": copy(w, F, "PROFIT_CENTER"),
        "RESPONSIBLE_COST_CENTER": copy(w, F, "RESPONSIBLE_COST_CENTER"),
        "PLANNING_ELEMENT": copy(w, F, "PLANNING_ELEMENT"),
        "ACCOUNT_ASSIGNMENT": copy(w, F, "ACCOUNT_ASSIGNMENT"),
        "BILLING_ELEMENT": copy(w, F, "BILLING_ELEMENT")})

    # 07 Settlement rules
    F = "07_settlement_rules"
    ok = _loadable(status, "Settlement rules")
    s = tables["cobrb"]
    s = s[(s["POSID"] + "/" + s["LFDNR"]).isin(ok)]
    files[F] = pd.DataFrame({
        "WBS_ELEMENT": copy(s, F, "WBS_ELEMENT"), "SEQUENCE": copy(s, F, "SEQUENCE"),
        "RECEIVER_TYPE": "CTR", "RECEIVER_COST_CENTER": copy(s, F, "RECEIVER_COST_CENTER"),
        "PERCENT": copy(s, F, "PERCENT"), "SETTLEMENT_TYPE": copy(s, F, "SETTLEMENT_TYPE")})

    # 08 / 09 Open items
    for F, table, key, obj in (("08_ar_open_items", "bsid", "KUNNR", "AR open items"),
                               ("09_ap_open_items", "bsik", "LIFNR", "AP open items")):
        ok = _loadable(status, obj)
        it = tables[table][item_key(tables[table]).isin(ok)]
        legacy_col = "LEGACY_CUSTOMER" if key == "KUNNR" else "LEGACY_VENDOR"
        legacy = copy(it, F, legacy_col)
        files[F] = pd.DataFrame({
            "COMPANY_CODE": copy(it, F, "COMPANY_CODE"),
            "BP_NUMBER": legacy.map(bp_of).fillna(""), legacy_col: legacy,
            "LEGACY_DOCUMENT": item_key(it), "DOCUMENT_DATE": copy(it, F, "DOCUMENT_DATE"),
            "POSTING_DATE": CUTOVER, "BASELINE_DATE": copy(it, F, "BASELINE_DATE"),
            "PAYMENT_TERMS": it["ZTERM"].map(lambda z: zterm.get(z, "") if z else ""),
            "DOCUMENT_CURRENCY": copy(it, F, "DOCUMENT_CURRENCY"),
            "AMOUNT_DOC_CURRENCY": copy(it, F, "AMOUNT_DOC_CURRENCY"),
            "AMOUNT_LOCAL_CURRENCY": copy(it, F, "AMOUNT_LOCAL_CURRENCY"),
            "DEBIT_CREDIT": copy(it, F, "DEBIT_CREDIT"), "RECON_ACCOUNT": copy(it, F, "RECON_ACCOUNT"),
            "OFFSET_ACCOUNT": CLEARING_ACCOUNT, "ITEM_TEXT": copy(it, F, "ITEM_TEXT")})

    rejected = status[status["STATUS"].isin(["NOT READY", "NOT READY (DEPENDENCY)"])].copy()
    return files, xref, rejected.reset_index(drop=True)


def manifest(files: dict[str, pd.DataFrame]) -> pd.DataFrame:
    return pd.DataFrame([{"SEQUENCE": seq, "FILE": f"{name}.csv", "OBJECT": obj,
                          "RECORDS": len(files[name]), "DEPENDS_ON": dep}
                         for seq, name, obj, dep in SEQUENCE])
