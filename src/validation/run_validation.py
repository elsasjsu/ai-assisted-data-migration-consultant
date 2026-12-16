"""
Cleanse the extracts, validate them, and produce the remediation workbook.

Usage (from the repository root):
    python -m src.validation.run_validation

Steps:
    1. Load the raw extracts (never modified).
    2. Count findings before cleansing (same checks as profiling).
    3. Apply AUTO-FIX rules and log every change.
    4. Re-run all checks and the selection rules on the cleansed data.
    5. Give every record a readiness status, including dependency blocking.
    6. Write the remediation workbook, the validation report and the metrics.

Outputs:
    data/processed/cleansed/*.csv            cleansed extracts (not committed)
    reports/validation/remediation_workbook.xlsx
    reports/validation/validation_report.html
    reports/validation/record_status.csv
    reports/validation/change_log.csv
    reports/validation/metrics.json
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from src.cleansing.cleanse import cleanse
from src.profiling.checks import run_checks, run_selection_preview
from src.profiling.loader import EXTRACTS, PROJECT_ROOT, RAW_DIR, load_extracts, load_value_maps
from src.validation.readiness import (DEPENDENCY, EXCLUDED, ISSUES, NOT_READY, OBJECTS, READY,
                                      assign_findings, readiness_summary, record_status)
from src.validation.report import render
from src.validation.rules import rule_catalog
from src.validation.workbook import build_workbook

REPORT_DIR = PROJECT_ROOT / "reports" / "validation"
CLEANSED_DIR = PROJECT_ROOT / "data" / "processed" / "cleansed"
ANSWER_KEY = PROJECT_ROOT / "data" / "ground_truth" / "injected_issues.csv"


def answer_key_handling(changes, findings, answer_key: Path) -> pd.DataFrame | None:
    if not answer_key.exists():
        return None
    key = pd.read_csv(answer_key, dtype=str, keep_default_na=False)
    key = key[key["CATEGORY"] == "DEFECT"]
    rows = []
    for rule, grp in key.groupby("RULE_ID"):
        injected = set(grp["RECORD_KEY"])
        fixed = injected & set(changes.loc[changes["RULE_ID"] == rule, "RECORD_KEY"])
        listed = (injected - fixed) & set(findings.loc[findings["RULE_ID"] == rule, "RECORD_KEY"])
        rows.append({"RULE_ID": rule, "INJECTED": len(injected), "AUTO_FIXED": len(fixed),
                     "IN_WORKBOOK": len(listed), "NOT_HANDLED": len(injected) - len(fixed) - len(listed)})
    return pd.DataFrame(rows)


def run(raw_dir: Path = RAW_DIR, out_dir: Path = REPORT_DIR, cleansed_dir: Path = CLEANSED_DIR,
        answer_key: Path = ANSWER_KEY) -> dict:
    raw = load_extracts(raw_dir)
    value_maps = load_value_maps()
    catalog = rule_catalog()

    _, before = run_checks(raw, value_maps)
    cleansed, changes = cleanse(raw)
    _, findings = run_checks(cleansed, value_maps)
    _, excluded = run_selection_preview(cleansed, value_maps)

    assigned = assign_findings(findings, cleansed)
    status = record_status(cleansed, assigned, excluded)
    readiness = readiness_summary(status)

    in_scope = int((status["STATUS"] != EXCLUDED).sum())
    loadable = int(status["STATUS"].isin([READY, ISSUES]).sum())
    financial = assigned[assigned["OBJECT_NAME"] == "Financial"][["RULE_ID", "CHECK", "RECORD_KEY", "DETAIL"]]
    handling = answer_key_handling(changes, findings, answer_key)

    metrics = {
        "findings_before": len(before),
        "critical_before": int((before["SEVERITY"] == "Critical").sum()),
        "auto_fixes": len(changes),
        "findings_after": len(findings),
        "critical_after": int((findings["SEVERITY"] == "Critical").sum()),
        "high_after": int((findings["SEVERITY"] == "High").sum()),
        "low_after": int((findings["SEVERITY"] == "Low").sum()),
        "records": len(status), "excluded": int((status["STATUS"] == EXCLUDED).sum()),
        "in_scope": in_scope, "loadable": loadable,
        "loadable_pct": round(loadable / in_scope * 100, 1) if in_scope else 0.0,
        "not_ready": int(status["STATUS"].isin([NOT_READY, DEPENDENCY]).sum()),
        "dependency": int((status["STATUS"] == DEPENDENCY).sum()),
        "financial_blockers": len(financial),
    }
    if handling is not None:
        metrics["injected"] = int(handling["INJECTED"].sum())
        metrics["handled"] = int((handling["AUTO_FIXED"] + handling["IN_WORKBOOK"]).sum())

    # ---- write outputs -------------------------------------------------------------
    cleansed_dir.mkdir(parents=True, exist_ok=True)
    for short, df in cleansed.items():
        df.to_csv(cleansed_dir / f"{EXTRACTS[short]}.csv", index=False)
    out_dir.mkdir(parents=True, exist_ok=True)
    status.to_csv(out_dir / "record_status.csv", index=False)
    changes.to_csv(out_dir / "change_log.csv", index=False)
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    # One workbook row per finding (a PS-006 finding covers all lines of a settlement rule).
    workbook_findings = assigned.drop_duplicates(["RULE_ID", "CHECK", "RECORD_KEY"])
    build_workbook(out_dir / "remediation_workbook.xlsx", findings=workbook_findings, catalog=catalog,
                   exclusions=excluded, changes=changes, status=status,
                   object_names=[o[0] for o in OBJECTS])

    remaining = (findings.groupby(["RULE_ID", "CHECK", "SEVERITY"]).size().rename("FINDINGS")
                 .reset_index())
    remaining["ACTION"] = remaining["RULE_ID"].map(catalog["ACTION"])
    remaining["OWNER"] = remaining["RULE_ID"].map(catalog["OWNER"])
    remaining["_o"] = remaining["SEVERITY"].map({"Critical": 0, "High": 1, "Low": 2})
    remaining = remaining.sort_values(["_o", "RULE_ID"]).drop(columns="_o")
    autofix = (changes.groupby("RULE_ID").size().rename("CORRECTIONS").reset_index())
    autofix["WHAT"] = autofix["RULE_ID"].map({
        "CC-001": "Duplicate cost center rows removed", "BP-001": "Duplicate partner rows removed",
        "BP-009": "Names trimmed / spaces collapsed", "GL-003": "Account text copied from chart of accounts",
        "OI-004": "Baseline date set to document date"})
    html = render(metrics=metrics, readiness=readiness, remaining=remaining, autofix=autofix,
                  financial=financial, handling=handling)
    (out_dir / "validation_report.html").write_text(html, encoding="utf-8")

    return {"metrics": metrics, "status": status, "changes": changes, "findings": findings,
            "assigned": assigned, "readiness": readiness, "handling": handling}


def main() -> None:
    m = run()["metrics"]
    print(f"Automatic corrections: {m['auto_fixes']}")
    print(f"Findings: {m['findings_before']} before cleansing -> {m['findings_after']} after "
          f"(Critical {m['critical_before']} -> {m['critical_after']})")
    print(f"Records loadable: {m['loadable']:,} of {m['in_scope']:,} in scope "
          f"({m['loadable_pct']}%); not ready: {m['not_ready']} "
          f"(incl. {m['dependency']} blocked by a dependency)")
    if "injected" in m:
        print(f"Injected defects handled: {m['handled']} of {m['injected']}")
    print(f"Workbook: {(REPORT_DIR / 'remediation_workbook.xlsx').relative_to(PROJECT_ROOT)}")
    print(f"Report:   {(REPORT_DIR / 'validation_report.html').relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
