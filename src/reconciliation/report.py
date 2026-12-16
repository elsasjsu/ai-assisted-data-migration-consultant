"""HTML reconciliation report for finance sign-off, same style as the other reports."""

from __future__ import annotations

from datetime import datetime
from html import escape

import pandas as pd

from src.profiling.report import CSS, _table

OK = '<span class="ok">✓ Pass</span>'


def _res(value: str) -> str:
    if value == "PASS":
        return OK
    if value.startswith("EXPLAINED"):
        return '<span class="badge sev-High"><span class="dot"></span>Explained</span>'
    return f'<span class="warn">✕ {escape(value.title())}</span>'


def _with_result(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["RESULT"] = out["RESULT"].map(_res)
    return out


def render(*, metrics: dict, summary: pd.DataFrame, manifest: pd.DataFrame, results: dict) -> str:
    m = metrics
    signoff = "✓ Ready" if m["finance_sign_off"] else "✕ Not ready"
    tiles = [
        ("Records in load files", f"{m['records_loaded']:,}", f"{m['load_files']} files in load order"),
        ("New BP numbers", f"{m['bp_cross_references']:,}", "Legacy customer/vendor → Business Partner"),
        ("Reconciliation checks passed", f"{m['checks_passed']} of {m['checks']}", "RC-001 to RC-005"),
        ("AR/AP lines reconciled to GL", f"{m['ar_ap_lines_reconciled']} of {m['ar_ap_lines']}",
         f"{m['unexplained_differences']} unexplained difference(s)"),
        ("Finance sign-off", signoff, "All checks must pass, zero tolerance"),
    ]
    tiles_html = "".join(f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div>'
                         f'<div class="d">{escape(d)}</div></div>' for k, v, d in tiles)

    summ = summary.copy()
    summ["RESULT"] = summ["RESULT"].map(lambda r: OK if r == "PASS" else '<span class="warn">✕ Fail</span>')

    rc1, rc2, rc3, rc4, rc5 = (_with_result(results[k]) for k in ("rc001", "rc002", "rc003", "rc004", "rc005"))
    money = {c: 2 for c in ("GL_BALANCE", "EXTRACTED_ITEMS", "LOADED_ITEMS", "NOT_LOADED",
                             "GL_VS_SUBLEDGER", "DIFFERENCE", "FROM_OPEN_ITEMS", "FROM_GL_BALANCES",
                             "CLEARING_BALANCE", "DUE_TO_OPEN_ITEMS_NOT_LOADED",
                             "DUE_TO_TRIAL_BALANCE_GAP")}

    open_points = []
    fin = results["rc004"]
    for _, r in fin[fin["RESULT"] != "PASS"].iterrows():
        if r["RESULT"] == "UNEXPLAINED DIFFERENCE":
            open_points.append(f"Company code {r['COMPANY_CODE']} {r['LEDGER']}: the GL reconciliation "
                               f"account differs from the extracted open items by {r['GL_VS_SUBLEDGER']:,.2f} "
                               f"{r['CURRENCY']} before any record was rejected – Finance must explain it (TB-002).")
        else:
            open_points.append(f"Company code {r['COMPANY_CODE']} {r['LEDGER']}: {abs(r['NOT_LOADED']):,.2f} "
                               f"{r['CURRENCY']} in rejected open items – load them once the remediation "
                               f"workbook findings are fixed.")
    for _, r in results["rc005"][results["rc005"]["RESULT"] != "PASS"].iterrows():
        text = (f"Company code {r['COMPANY_CODE']}: migration clearing account 199999 is "
                f"{r['CLEARING_BALANCE']:,.2f} {r['CURRENCY']} instead of zero – "
                f"{r['DUE_TO_OPEN_ITEMS_NOT_LOADED']:,.2f} from open items not loaded")
        if abs(r["DUE_TO_TRIAL_BALANCE_GAP"]) >= 0.005:
            text += (f" and {r['DUE_TO_TRIAL_BALANCE_GAP']:,.2f} because the trial balance does not "
                     f"net to zero (TB-001: incomplete GL balance extract)")
        open_points.append(text + ".")
    points_html = ("<ul>" + "".join(f"<li>{escape(p)}</li>" for p in open_points) + "</ul>"
                   if open_points else '<p class="ok">✓ No open points</p>')

    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Reconciliation Report – Cascade Industrial</title>
<style>{CSS} li {{ margin:6px 0; }} td:last-child {{ white-space:nowrap; }}</style></head>
<body><main>
<h1>Reconciliation Report</h1>
<p class="sub">Cascade Industrial Corp. <i>(fictional)</i> · SAP ECC → S/4HANA · load files vs source extracts · generated {generated}</p>
<div class="tiles">{tiles_html}</div>

<h2>Summary</h2>
{_table(summ, num_cols=("LINES", "PASSED"), raw_cols=("RESULT",))}

<h2>Open points for finance sign-off</h2>
{points_html}

<h2>Load sequence</h2>
<p class="sub">Files in <code>data/load/</code>, loaded in this order (functional spec, section 3).</p>
{_table(manifest, num_cols=("SEQUENCE", "RECORDS"))}

<h2>RC-001 · Record counts</h2>
<p class="sub">Every extracted record is accounted for: loaded, rejected (not ready), excluded by selection, or removed as an exact duplicate.</p>
{_table(rc1, num_cols=("EXTRACTED", "LOADED", "REJECTED", "EXCLUDED", "DUPLICATES_REMOVED", "UNEXPLAINED"), raw_cols=("RESULT",))}

<h2>RC-002 · Keys and references</h2>
<p class="sub">Every loaded record has a target key, and every reference points to a record loaded earlier.</p>
{_table(rc2, num_cols=("RECORDS", "FAILURES"), raw_cols=("RESULT",))}

<h2>RC-003 · Field values</h2>
<p class="sub">Loaded values compared with the cleansed source for every record, after value mapping.</p>
{_table(rc3, num_cols=("RECORDS", "MISMATCHES"), raw_cols=("RESULT",))}

<h2>RC-004 · AR/AP totals vs GL reconciliation accounts</h2>
<p class="sub">Local currency, zero tolerance. <b>Explained</b> = the difference equals open items rejected
in validation. <b>Unexplained</b> = the GL and the open-item subledger already differed in ECC.</p>
{_table(rc4[["COMPANY_CODE", "LEDGER", "CURRENCY", "GL_BALANCE", "LOADED_ITEMS", "NOT_LOADED", "GL_VS_SUBLEDGER", "RESULT"]], num_cols=tuple(money), decimals=money, raw_cols=("RESULT",))}
<p class="note">All columns, including extracted totals and the total difference, are in <code>rc004_financial_totals.csv</code>.</p>

<h2>RC-005 · Migration clearing account 199999</h2>
<p class="sub">Open items and the GL balances of all other accounts are posted against 199999. When
everything is complete, it nets to zero. (The GL balance load is simulated here.)</p>
{_table(rc5, num_cols=tuple(money), decimals=money, raw_cols=("RESULT",))}
<p class="note">Clearing balance = open items not loaded (RC-004) − trial balance net (TB-001).</p>

<footer>All data is synthetic and the client is fictional. The load files stand in for the S/4HANA
target. Generated by <code>python -m src.reconciliation.run_reconciliation</code>.</footer>
</main></body></html>"""
