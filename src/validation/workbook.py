"""Build the remediation workbook sent to business data owners.

Sheets:
    How to use        - what to edit, status values, an example row
    Summary           - live counts (formulas) of findings by area, severity and status,
                        and record readiness by object
    BP findings, CO-GL findings, PS findings, Open item findings, Financial findings
                      - one row per finding; owners update Status / Corrected value / Comment
    Exclusions        - records excluded by selection rules, for business sign-off
    Auto-fixes        - every automatic correction, with before and after values
    Record status     - readiness status of every record
    Rules             - rule reference from the functional spec
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

FONT = "Arial"
HEADER_FILL = PatternFill("solid", fgColor="1F3864")
EDIT_FILL = PatternFill("solid", fgColor="FFF2CC")  # cells owners fill in
SEVERITY_FILL = {"Critical": "F8D7DA", "High": "FDE7D9", "Low": "FFF8DB"}
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(bottom=THIN)

FINDING_STATUSES = ["Open", "In progress", "Fixed in source", "Accepted risk", "Not an issue"]
EXCLUSION_DECISIONS = ["Approve exclusion", "Migrate anyway", "Needs discussion"]

FINDING_SHEETS = [
    ("BP findings", ("BP", "GL-002")),
    ("CO-GL findings", ("CC", "GL-003", "GL-004")),
    ("PS findings", ("PS",)),
    ("Open item findings", ("OI",)),
    ("Financial findings", ("TB", "GL-001")),
]
FINDING_COLUMNS = [
    ("Finding ID", 12), ("Rule ID", 9), ("Severity", 10), ("Action", 11), ("Owner", 24),
    ("Object", 16), ("Record key", 26), ("Problem", 42), ("Detail", 34), ("Suggested fix", 60),
    ("Status", 16), ("Corrected value", 20), ("Comment", 36),
]
EDITABLE = {"Status", "Corrected value", "Comment", "Decision"}


def _font(bold=False, color="000000", size=10):
    return Font(name=FONT, bold=bold, color=color, size=size)


def _header(ws, columns, row=1):
    for c, (name, width) in enumerate(columns, 1):
        cell = ws.cell(row=row, column=c, value=name)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = EDIT_FILL if name in EDITABLE else HEADER_FILL
        if name in EDITABLE:
            cell.font = _font(bold=True, color="000000")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(c)].width = width
    ws.row_dimensions[row].height = 30
    ws.freeze_panes = ws.cell(row=row + 1, column=1)


def _write_rows(ws, columns, rows, start=2):
    names = [c[0] for c in columns]
    for r, values in enumerate(rows, start):
        for c, name in enumerate(names, 1):
            cell = ws.cell(row=r, column=c, value=values.get(name, ""))
            cell.font = _font()
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=name in ("Problem", "Detail", "Suggested fix", "Comment", "Reason"))
            if name in EDITABLE:
                cell.fill = EDIT_FILL
            if name == "Severity" and values.get(name) in SEVERITY_FILL:
                cell.fill = PatternFill("solid", fgColor=SEVERITY_FILL[values[name]])
    last = start + len(rows) - 1
    if rows:
        ws.auto_filter.ref = f"A{start - 1}:{get_column_letter(len(columns))}{last}"
    return last


def _dropdown(ws, column_name, columns, options, first, last):
    if last < first:
        return
    col = get_column_letter([c[0] for c in columns].index(column_name) + 1)
    dv = DataValidation(type="list", formula1='"' + ",".join(options) + '"', allow_blank=False)
    ws.add_data_validation(dv)
    dv.add(f"{col}{first}:{col}{last}")


def _sheet_for(rule: str) -> str:
    for name, prefixes in FINDING_SHEETS:
        if any(rule == p or rule.startswith(p + "-") or (len(p) == 2 and rule[:2] == p) for p in prefixes):
            return name
    return "BP findings"


def build_workbook(path: Path, *, findings: pd.DataFrame, catalog: pd.DataFrame,
                   exclusions: pd.DataFrame, changes: pd.DataFrame, status: pd.DataFrame,
                   object_names: list[str]) -> None:
    wb = Workbook()

    # ---- How to use -------------------------------------------------------------
    ws = wb.active
    ws.title = "How to use"
    ws.column_dimensions["A"].width = 26
    ws.column_dimensions["B"].width = 95
    lines = [
        ("Remediation workbook – Cascade Industrial Corp. (fictional)", None),
        ("Purpose", "Data-quality findings from the migration validation run. Each finding links to a "
                    "rule in docs/02_functional_spec.md. Please fix the record in the source system "
                    "(ECC) or record your decision, then update the yellow columns."),
        ("Cells to edit", "Only the yellow columns: Status, Corrected value and Comment on the findings "
                          "sheets, and Decision / Comment on the Exclusions sheet. Do not change other cells."),
        ("Status values", "Open · In progress · Fixed in source · Accepted risk · Not an issue"),
        ("Severity", "Critical = the record cannot be loaded. High = loads, but must be fixed before "
                     "go-live. Low = accepted risk or cosmetic."),
        ("Action", "REMEDIATE = correct the record in ECC. REVIEW = business decision needed. "
                   "AUTO-FIX = corrected automatically (see the Auto-fixes sheet)."),
        ("Summary", "The Summary sheet counts open findings with formulas and updates as you change Status."),
        ("Example row", "How a completed finding looks (yellow = columns you fill in):"),
    ]
    for r, (k, v) in enumerate(lines, 1):
        ws.cell(row=r, column=1, value=k).font = _font(bold=True, size=14 if r == 1 else 10)
        if v:
            c = ws.cell(row=r, column=2, value=v)
            c.font = _font()
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ex_row = len(lines) + 2
    example = {"Finding ID": "F-0001", "Rule ID": "BP-003", "Severity": "High", "Action": "REMEDIATE",
               "Owner": "AR/AP master data owner", "Object": "Customers", "Record key": "0000100036",
               "Problem": "Postal code does not match the country format", "Detail": "US 4471",
               "Suggested fix": "Correct the postal code to the country format.",
               "Status": "Fixed in source", "Corrected value": "44710",
               "Comment": "Corrected in XD02 on 2027-01-08 (example)"}
    for i, (name, _width) in enumerate(FINDING_COLUMNS):
        r = ex_row + i
        k = ws.cell(row=r, column=1, value=name)
        k.font = _font(bold=True)
        v = ws.cell(row=r, column=2, value=example[name])
        v.font = _font(color="555555")
        v.alignment = Alignment(wrap_text=True, vertical="top")
        if name in EDITABLE:
            k.fill = EDIT_FILL
            v.fill = EDIT_FILL

    # ---- Summary (formulas) -----------------------------------------------------
    summ = wb.create_sheet("Summary")
    summ.column_dimensions["A"].width = 24
    for col in "BCDEFGHI":
        summ.column_dimensions[col].width = 15

    # ---- Findings sheets ------------------------------------------------------------
    cat = catalog
    findings = findings.copy()
    findings["SHEET"] = findings["RULE_ID"].map(_sheet_for)
    findings = findings.sort_values(["SHEET", "RULE_ID", "RECORD_KEY"]).reset_index(drop=True)
    findings["FINDING_ID"] = [f"F-{i:04d}" for i in range(1, len(findings) + 1)]
    sheet_ranges = {}
    for sheet_name, _ in FINDING_SHEETS:
        ws = wb.create_sheet(sheet_name)
        _header(ws, FINDING_COLUMNS)
        part = findings[findings["SHEET"] == sheet_name]
        rows = [{
            "Finding ID": f["FINDING_ID"], "Rule ID": f["RULE_ID"],
            "Severity": cat.at[f["RULE_ID"], "SEVERITY"], "Action": cat.at[f["RULE_ID"], "ACTION"],
            "Owner": cat.at[f["RULE_ID"], "OWNER"], "Object": f["OBJECT_NAME"],
            "Record key": f["RECORD_KEY"], "Problem": f["CHECK"], "Detail": f["DETAIL"],
            "Suggested fix": cat.at[f["RULE_ID"], "SUGGESTED_FIX"], "Status": "Open",
        } for _, f in part.iterrows()]
        last = _write_rows(ws, FINDING_COLUMNS, rows)
        _dropdown(ws, "Status", FINDING_COLUMNS, FINDING_STATUSES, 2, max(last, 2))
        sheet_ranges[sheet_name] = max(last, 2)

    # ---- Exclusions -----------------------------------------------------------------
    ex_cols = [("Rule ID", 10), ("Object", 16), ("Record key", 16), ("Reason", 52),
               ("Decision", 22), ("Comment", 40)]
    ws = wb.create_sheet("Exclusions")
    _header(ws, ex_cols)
    reasons = {"SEL-001": "One-time (CPD) account – not created as a Business Partner",
               "SEL-002": "Flagged for deletion and no open items",
               "SEL-003": "No postings in the 24 months before cutover and no open items",
               "SEL-004": "Cost center expired before cutover and not referenced"}
    obj_of = dict(zip(status["RECORD_KEY"], status["OBJECT"]))
    rows = [{"Rule ID": r["RULE_ID"], "Object": obj_of.get(r["RECORD_KEY"], ""),
             "Record key": r["RECORD_KEY"], "Reason": reasons.get(r["RULE_ID"], ""),
             "Decision": "Approve exclusion"} for _, r in exclusions.iterrows()]
    last = _write_rows(ws, ex_cols, rows)
    _dropdown(ws, "Decision", ex_cols, EXCLUSION_DECISIONS, 2, max(last, 2))
    excl_last = max(last, 2)

    # ---- Auto-fixes -----------------------------------------------------------------
    fx_cols = [("Rule ID", 10), ("Table", 10), ("Record key", 28), ("Field", 10),
               ("Before", 40), ("After", 40), ("Change", 12)]
    ws = wb.create_sheet("Auto-fixes")
    _header(ws, fx_cols)
    rows = [{"Rule ID": c["RULE_ID"], "Table": c["TABLE"], "Record key": c["RECORD_KEY"],
             "Field": c["FIELD"], "Before": repr(c["BEFORE"]) if c["FIELD"] == "NAME1" else c["BEFORE"],
             "After": c["AFTER"], "Change": c["CHANGE"]} for _, c in changes.iterrows()]
    fx_last = max(_write_rows(ws, fx_cols, rows), 2)

    # ---- Record status ----------------------------------------------------------------
    st_cols = [("Object", 18), ("Record key", 28), ("Status", 26), ("Worst severity", 14),
               ("Reason", 60)]
    ws = wb.create_sheet("Record status")
    _header(ws, st_cols)
    rows = [{"Object": s["OBJECT"], "Record key": s["RECORD_KEY"], "Status": s["STATUS"],
             "Worst severity": s["WORST_SEVERITY"], "Reason": s["REASON"]} for _, s in status.iterrows()]
    st_last = max(_write_rows(ws, st_cols, rows), 2)
    # "Status" here is a result, not an input
    for r in range(2, st_last + 1):
        ws.cell(row=r, column=3).fill = PatternFill()
    ws.cell(row=1, column=3).fill = HEADER_FILL
    ws.cell(row=1, column=3).font = _font(bold=True, color="FFFFFF")

    # ---- Rules ------------------------------------------------------------------------
    ru_cols = [("Rule ID", 10), ("Rule", 80), ("Severity", 10), ("Action", 12), ("Owner", 26),
               ("Suggested fix", 70)]
    ws = wb.create_sheet("Rules")
    _header(ws, ru_cols)
    rows = [{"Rule ID": r["RULE_ID"], "Rule": r["RULE"], "Severity": r["SEVERITY"],
             "Action": r["ACTION"], "Owner": r["OWNER"], "Suggested fix": r["SUGGESTED_FIX"]}
            for _, r in catalog.iterrows()]
    _write_rows(ws, ru_cols, rows)

    # ---- Summary content (formulas referencing the sheets above) ---------------------
    s = summ
    s["A1"] = "Migration validation – summary"
    s["A1"].font = _font(bold=True, size=14)
    s["A2"] = "Counts are formulas: they update as owners change Status on the findings sheets."
    s["A2"].font = _font(color="555555")

    s["A4"] = "Findings by area"
    s["A4"].font = _font(bold=True, size=12)
    heads = ["Area", "Critical", "High", "Low", "Total", "Open", "Resolved", "% resolved"]
    for c, h in enumerate(heads, 1):
        cell = s.cell(row=5, column=c, value=h)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
    r = 6
    for sheet_name, _ in FINDING_SHEETS:
        last = sheet_ranges[sheet_name]
        ref = f"'{sheet_name}'"
        sev = f"{ref}!$C$2:$C${last}"
        stat = f"{ref}!$K$2:$K${last}"
        s.cell(row=r, column=1, value=sheet_name)
        s.cell(row=r, column=2, value=f'=COUNTIFS({sev},"Critical")')
        s.cell(row=r, column=3, value=f'=COUNTIFS({sev},"High")')
        s.cell(row=r, column=4, value=f'=COUNTIFS({sev},"Low")')
        s.cell(row=r, column=5, value=f"=SUM(B{r}:D{r})")
        s.cell(row=r, column=6, value=f'=COUNTIFS({stat},"Open")+COUNTIFS({stat},"In progress")')
        s.cell(row=r, column=7, value=f"=E{r}-F{r}")
        s.cell(row=r, column=8, value=f'=IF(E{r}=0,"-",G{r}/E{r})')
        s.cell(row=r, column=8).number_format = "0.0%"
        r += 1
    s.cell(row=r, column=1, value="Total")
    for c in range(2, 8):
        col = get_column_letter(c)
        s.cell(row=r, column=c, value=f"=SUM({col}6:{col}{r - 1})")
    s.cell(row=r, column=8, value=f'=IF(E{r}=0,"-",G{r}/E{r})')
    s.cell(row=r, column=8).number_format = "0.0%"
    for c in range(1, 9):
        s.cell(row=r, column=c).font = _font(bold=True)
    for rr in range(6, r):
        for c in range(1, 9):
            s.cell(row=rr, column=c).font = _font()

    r += 2
    s.cell(row=r, column=1, value="Record readiness by object").font = _font(bold=True, size=12)
    r += 1
    heads = ["Object", "Records", "Ready", "Ready with issues", "Not ready",
             "Not ready (dependency)", "Excluded", "Loadable %"]
    for c, h in enumerate(heads, 1):
        cell = s.cell(row=r, column=c, value=h)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(wrap_text=True)
    s.row_dimensions[r].height = 30
    first = r + 1
    obj_rng = f"'Record status'!$A$2:$A${st_last}"
    st_rng = f"'Record status'!$C$2:$C${st_last}"
    for name in object_names:
        r += 1
        s.cell(row=r, column=1, value=name).font = _font()
        s.cell(row=r, column=2, value=f'=COUNTIFS({obj_rng},A{r})')
        for c, label in ((3, "READY"), (4, "READY WITH ISSUES"), (5, "NOT READY"),
                         (6, "NOT READY (DEPENDENCY)"), (7, "EXCLUDED")):
            s.cell(row=r, column=c, value=f'=COUNTIFS({obj_rng},A{r},{st_rng},"{label}")')
        s.cell(row=r, column=8, value=f'=IF(B{r}-G{r}=0,"-",(C{r}+D{r})/(B{r}-G{r}))')
        s.cell(row=r, column=8).number_format = "0.0%"
        for c in range(2, 9):
            s.cell(row=r, column=c).font = _font()
    r += 1
    s.cell(row=r, column=1, value="Total").font = _font(bold=True)
    for c in range(2, 8):
        col = get_column_letter(c)
        s.cell(row=r, column=c, value=f"=SUM({col}{first}:{col}{r - 1})").font = _font(bold=True)
    s.cell(row=r, column=8, value=f'=IF(B{r}-G{r}=0,"-",(C{r}+D{r})/(B{r}-G{r}))').font = _font(bold=True)
    s.cell(row=r, column=8).number_format = "0.0%"

    r += 2
    s.cell(row=r, column=1, value="Exclusions awaiting sign-off").font = _font(bold=True, size=12)
    r += 1
    dec = f"'Exclusions'!$E$2:$E${excl_last}"
    s.cell(row=r, column=1, value="Records to exclude").font = _font()
    s.cell(row=r, column=2, value=f"=COUNTA('Exclusions'!$C$2:$C${excl_last})").font = _font()
    r += 1
    s.cell(row=r, column=1, value="Marked 'Migrate anyway'").font = _font()
    s.cell(row=r, column=2, value=f'=COUNTIFS({dec},"Migrate anyway")').font = _font()
    r += 1
    s.cell(row=r, column=1, value="Automatic corrections").font = _font()
    s.cell(row=r, column=2, value=f"=COUNTA('Auto-fixes'!$A$2:$A${fx_last})").font = _font()

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
