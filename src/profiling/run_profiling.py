"""
Profile the legacy extracts and write the profiling report.

Usage (from the repository root):
    python -m src.profiling.run_profiling

Outputs in reports/profiling/:
    profiling_report.html   - the report to open in a browser
    field_profile.csv       - one row per column of every extract
    check_summary.csv       - one row per check, with the rule ID and finding count
    check_findings.csv      - every failing record key
    selection_preview.csv   - records the selection rules will exclude
    profile_summary.json    - metadata only (no record values); input for the AI step
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from src.profiling.checks import financial_overview, run_checks, run_selection_preview
from src.profiling.field_profile import profile_tables
from src.profiling.loader import (EXTRACTS, PROJECT_ROOT, RAW_DIR, check_manifest,
                                  load_extracts, load_value_maps)
from src.profiling.report import render

REPORT_DIR = PROJECT_ROOT / "reports" / "profiling"
ANSWER_KEY = PROJECT_ROOT / "data" / "ground_truth" / "injected_issues.csv"

TABLE_TITLES = {
    "CSKS_cost_centers": "Cost centers", "CSKB_cost_elements": "Cost elements",
    "SKB1_gl_accounts": "GL accounts (company code)", "KNA1_customers": "Customers – general data",
    "KNB1_customer_company_codes": "Customers – company code data",
    "LFA1_vendors": "Vendors – general data", "LFB1_vendor_company_codes": "Vendors – company code data",
    "PROJ_projects": "Project definitions", "PRPS_wbs_elements": "WBS elements",
    "COBRB_settlement_rules": "Settlement rules", "BSID_ar_open_items": "Open AR items",
    "BSIK_ap_open_items": "Open AP items", "GL_BALANCES_cutover": "GL balances at cutover",
}


def compare_with_answer_key(details: pd.DataFrame, selection_details: pd.DataFrame,
                            answer_key: Path = ANSWER_KEY) -> pd.DataFrame | None:
    if not answer_key.exists():
        return None
    key = pd.read_csv(answer_key, dtype=str, keep_default_na=False)
    found = pd.concat([details[["RULE_ID", "RECORD_KEY"]], selection_details], ignore_index=True)
    rows = []
    for rule, group in key.groupby("RULE_ID"):
        injected = set(group["RECORD_KEY"])
        flagged = set(found.loc[found["RULE_ID"] == rule, "RECORD_KEY"])
        rows.append({"RULE_ID": rule, "TYPE": group["CATEGORY"].iloc[0].title(),
                     "INJECTED": len(injected), "DETECTED": len(injected & flagged),
                     "ADDITIONAL": len(flagged - injected)})
    return pd.DataFrame(rows)


def profile_summary_json(field_profile: pd.DataFrame, check_summary: pd.DataFrame) -> dict:
    """Metadata only. Values of personal-data columns are never included."""
    tables = {}
    for _, r in field_profile.iterrows():
        col = {"type": r["TYPE"], "fill_rate": r["FILL_RATE"], "distinct": int(r["DISTINCT"]),
               "patterns": r["TOP_PATTERNS"], "personal_data": bool(r["PII"])}
        if not r["PII"]:
            col["top_values"] = r["TOP_VALUES"]
            col["min"], col["max"] = str(r["MIN"]), str(r["MAX"])
        tables.setdefault(r["TABLE"], {"rows": int(r["ROWS"]), "columns": {}})
        tables[r["TABLE"]]["columns"][r["COLUMN"]] = col
    checks = check_summary[["RULE_ID", "CHECK", "SEVERITY", "CHECKED", "FINDINGS"]].to_dict("records")
    return {"tables": tables, "checks": checks}


def run(raw_dir: Path = RAW_DIR, out_dir: Path = REPORT_DIR, answer_key: Path = ANSWER_KEY) -> dict:
    tables = load_extracts(raw_dir)
    value_maps = load_value_maps()
    manifest = check_manifest(tables, raw_dir)
    field_profile = profile_tables(tables, EXTRACTS)
    check_summary, check_details = run_checks(tables, value_maps)
    selection, selection_details = run_selection_preview(tables, value_maps)
    trial_balance, recon = financial_overview(tables)
    comparison = compare_with_answer_key(check_details, selection_details, answer_key)

    out_dir.mkdir(parents=True, exist_ok=True)
    field_profile.to_csv(out_dir / "field_profile.csv", index=False)
    check_summary.to_csv(out_dir / "check_summary.csv", index=False)
    check_details.to_csv(out_dir / "check_findings.csv", index=False)
    selection_details.to_csv(out_dir / "selection_preview.csv", index=False)
    (out_dir / "profile_summary.json").write_text(
        json.dumps(profile_summary_json(field_profile, check_summary), indent=2), encoding="utf-8")
    html = render(manifest=manifest, field_profile=field_profile, check_summary=check_summary,
                  selection=selection, trial_balance=trial_balance, recon=recon,
                  answer_key_comparison=comparison, table_titles=TABLE_TITLES)
    (out_dir / "profiling_report.html").write_text(html, encoding="utf-8")

    return {"manifest": manifest, "field_profile": field_profile, "check_summary": check_summary,
            "check_details": check_details, "selection": selection, "comparison": comparison}


def main() -> None:
    result = run()
    cs, comp = result["check_summary"], result["comparison"]
    print(f"Profiled {int(result['manifest']['RECEIVED'].sum()):,} records in "
          f"{len(result['manifest'])} extracts")
    print(f"Checks with findings: {(cs['FINDINGS'] > 0).sum()} of {len(cs)} "
          f"({cs['FINDINGS'].sum():,} findings)")
    if comp is not None:
        defects = comp[comp["TYPE"] == "Defect"]
        print(f"Injected defects detected: {defects['DETECTED'].sum()} of {defects['INJECTED'].sum()}")
    print(f"Report: {(REPORT_DIR / 'profiling_report.html').relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
