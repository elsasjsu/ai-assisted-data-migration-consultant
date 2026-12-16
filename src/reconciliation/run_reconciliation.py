"""
Build the load files and reconcile them against the source.

Usage (from the repository root):
    python -m src.reconciliation.run_reconciliation

Outputs in reports/reconciliation/:
    reconciliation_report.html    finance sign-off report
    rc001_record_counts.csv ... rc005_clearing_account.csv
    metrics.json
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from src.load.run_load import LOAD_DIR
from src.load.run_load import run as run_load
from src.profiling.loader import PROJECT_ROOT, RAW_DIR
from src.reconciliation.reconcile import (rc001_counts, rc002_keys, rc003_fields, rc004_financial,
                                          rc005_clearing)
from src.reconciliation.report import render

REPORT_DIR = PROJECT_ROOT / "reports" / "reconciliation"


def run(raw_dir: Path = RAW_DIR, load_dir: Path = LOAD_DIR, out_dir: Path = REPORT_DIR) -> dict:
    r = run_load(raw_dir, load_dir)
    results = {
        "rc001": rc001_counts(r["raw"], r["status"], r["files"], r["changes"]),
        "rc002": rc002_keys(r["files"], r["xref"]),
        "rc003": rc003_fields(r["cleansed"], r["files"], r["value_maps"], r["sources"]),
        "rc004": rc004_financial(r["raw"], r["files"]),
        "rc005": rc005_clearing(r["raw"], r["files"]),
    }
    summary = pd.DataFrame([
        {"RULE_ID": "RC-001", "CHECK": "Record counts: extracted = loaded + rejected + excluded + duplicates",
         "LINES": len(results["rc001"]), "PASSED": int((results["rc001"]["RESULT"] == "PASS").sum())},
        {"RULE_ID": "RC-002", "CHECK": "Keys and references resolve in the target",
         "LINES": len(results["rc002"]), "PASSED": int((results["rc002"]["RESULT"] == "PASS").sum())},
        {"RULE_ID": "RC-003", "CHECK": "Field values match the source after mapping",
         "LINES": len(results["rc003"]), "PASSED": int((results["rc003"]["RESULT"] == "PASS").sum())},
        {"RULE_ID": "RC-004", "CHECK": "Loaded AR/AP totals equal the GL reconciliation accounts",
         "LINES": len(results["rc004"]), "PASSED": int((results["rc004"]["RESULT"] == "PASS").sum())},
        {"RULE_ID": "RC-005", "CHECK": "Migration clearing account 199999 is zero",
         "LINES": len(results["rc005"]), "PASSED": int((results["rc005"]["RESULT"] == "PASS").sum())},
    ])
    summary["RESULT"] = ["PASS" if p == n else "FAIL" for p, n in zip(summary["PASSED"], summary["LINES"])]

    loaded_records = int(r["manifest"]["RECORDS"].sum())
    fin = results["rc004"]
    metrics = {
        "load_files": len(r["manifest"]), "records_loaded": loaded_records,
        "bp_cross_references": len(r["xref"]), "records_rejected": len(r["rejected"]),
        "checks_passed": int((summary["RESULT"] == "PASS").sum()), "checks": len(summary),
        "ar_ap_lines_reconciled": int((fin["RESULT"] == "PASS").sum()), "ar_ap_lines": len(fin),
        "unexplained_differences": int((fin["RESULT"] == "UNEXPLAINED DIFFERENCE").sum()),
        "finance_sign_off": bool((summary["RESULT"] == "PASS").all()),
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    names = {"rc001": "rc001_record_counts", "rc002": "rc002_keys", "rc003": "rc003_field_values",
             "rc004": "rc004_financial_totals", "rc005": "rc005_clearing_account"}
    for k, df in results.items():
        df.to_csv(out_dir / f"{names[k]}.csv", index=False)
    summary.to_csv(out_dir / "reconciliation_summary.csv", index=False)
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    (out_dir / "reconciliation_report.html").write_text(
        render(metrics=metrics, summary=summary, manifest=r["manifest"], results=results),
        encoding="utf-8")
    return {"metrics": metrics, "summary": summary, **results, "load": r}


def main() -> None:
    res = run()
    m = res["metrics"]
    print(f"Load files: {m['load_files']} ({m['records_loaded']:,} records, "
          f"{m['bp_cross_references']:,} new BP numbers, {m['records_rejected']} rejected)")
    for _, s in res["summary"].iterrows():
        print(f"  {s['RULE_ID']}  {s['RESULT']:<4}  {s['PASSED']}/{s['LINES']}  {s['CHECK']}")
    print(f"AR/AP lines reconciled to GL: {m['ar_ap_lines_reconciled']} of {m['ar_ap_lines']} "
          f"({m['unexplained_differences']} unexplained)")
    print(f"Finance sign-off: {'READY' if m['finance_sign_off'] else 'NOT READY'}")
    print(f"Report: {(REPORT_DIR / 'reconciliation_report.html').relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
