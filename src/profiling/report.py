"""Render the profiling results as one self-contained HTML page (no external files)."""

from __future__ import annotations

from datetime import datetime
from html import escape

import pandas as pd

CSS = """
:root { --plane:#f9f9f9; --surface:#ffffff; --ink:#191919; --ink2:#666666;
  --line:#e7e7e7; --axis:#c2c2c2; --bar:#257de0; --good:#0aac23; --goodtext:#006c10;
  --high:#f18a59; --critical:#dc3c3d; --low:#fbb315; --ring:rgba(11,11,11,0.10); }
@media (prefers-color-scheme: dark) {
  :root { --plane:#0b0b0b; --surface:#191919; --ink:#efefef; --ink2:#9c9c9c;
    --line:#303030; --axis:#474747; --bar:#338ced; --goodtext:#53c556;
    --ring:rgba(255,255,255,0.10); } }
* { box-sizing: border-box; }
body { margin:0; background:var(--plane); color:var(--ink);
  font:14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width:1180px; margin:0 auto; padding:32px 24px 64px; }
h1 { font-size:26px; margin:0 0 4px; } h2 { font-size:18px; margin:40px 0 4px; }
.sub, .note { color:var(--ink2); margin:0 0 16px; } .note { font-size:13px; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:24px 0 8px; }
.tile, .card { background:var(--surface); border:1px solid var(--ring); border-radius:10px; }
.tile { padding:16px 18px; } .tile .k { color:var(--ink2); font-size:13px; }
.tile .v { font-size:28px; font-weight:600; margin-top:2px; } .tile .d { color:var(--ink2); font-size:12px; }
.card { overflow-x:auto; }
table { border-collapse:collapse; width:100%; }
th, td { text-align:left; padding:8px 12px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--ink2); font-weight:500; font-size:12px; text-transform:uppercase; letter-spacing:.03em; }
tr:last-child td { border-bottom:none; }
td:first-child { white-space:nowrap; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
code, .mono { font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12.5px; }
.badge { display:inline-flex; align-items:center; gap:6px; white-space:nowrap; }
.dot { width:10px; height:10px; border-radius:50%; display:inline-block; }
.sev-Critical .dot { background:var(--critical); } .sev-High .dot { background:var(--high); }
.sev-Low .dot { background:var(--low); }
.ok { color:var(--goodtext); font-weight:600; } .warn { color:var(--critical); font-weight:600; }
.meter { display:flex; align-items:center; gap:8px; min-width:150px; }
.track { flex:1; height:8px; background:var(--line); border-radius:4px; overflow:hidden; }
.meter .mono { min-width:48px; text-align:right; }
.fill { height:100%; background:var(--bar); border-radius:4px; }
details { background:var(--surface); border:1px solid var(--ring); border-radius:10px; margin:8px 0; }
summary { cursor:pointer; padding:12px 16px; font-weight:600; }
summary span { color:var(--ink2); font-weight:400; }
footer { margin-top:48px; color:var(--ink2); font-size:12px; }
"""


def _fmt(v, decimals: int = 0) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)) or v == "":
        return ""
    if isinstance(v, (int, float)):
        text = f"{v:,.{decimals}f}"
        return text[1:] if text.startswith("-") and float(text[1:].replace(",", "")) == 0 else text
    return escape(str(v))


def _table(df: pd.DataFrame, num_cols=(), decimals=None, raw_cols=()) -> str:
    decimals = decimals or {}
    def label(c):
        return escape(c.replace("_", " ").capitalize())
    head = "".join(f'<th class="num">{label(c)}</th>' if c in num_cols else f"<th>{label(c)}</th>"
                   for c in df.columns)
    body = []
    for _, row in df.iterrows():
        cells = []
        for c in df.columns:
            v = row[c]
            if c in raw_cols:
                cells.append(f"<td>{v}</td>")
            elif c in num_cols:
                cells.append(f'<td class="num">{_fmt(v, decimals.get(c, 0))}</td>')
            else:
                cells.append(f"<td>{_fmt(v)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f'<div class="card"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def _severity(sev: str) -> str:
    return f'<span class="badge sev-{sev}"><span class="dot"></span>{sev}</span>'


def _status(findings: int) -> str:
    return '<span class="ok">✓ Pass</span>' if findings == 0 else f'<span class="warn">✕ {findings:,}</span>'


def _meter(rate: float, filled: int, rows: int) -> str:
    pct = rate * 100
    return (f'<div class="meter" title="{filled:,} of {rows:,} filled"><div class="track">'
            f'<div class="fill" style="width:{pct:.1f}%"></div></div>'
            f'<span class="mono">{pct:.1f}%</span></div>')


def render(*, manifest, field_profile, check_summary, selection, trial_balance, recon,
           answer_key_comparison, table_titles) -> str:
    total_records = int(manifest["RECEIVED"].sum())
    complete = bool(manifest["COMPLETE"].all())
    checks_with_findings = int((check_summary["FINDINGS"] > 0).sum())
    critical = int(check_summary.loc[check_summary["SEVERITY"] == "Critical", "FINDINGS"].sum())
    total_findings = int(check_summary["FINDINGS"].sum())

    tiles = [
        ("Records profiled", f"{total_records:,}", f"{len(manifest)} extracts, cutover "
         f"{manifest['CUTOVER_DATE'].iloc[0]}"),
        ("Extract completeness", "✓ Complete" if complete else "✕ Incomplete",
         "Record counts match the manifest" if complete else "See the manifest table"),
        ("Checks with findings", f"{checks_with_findings} of {len(check_summary)}",
         f"{total_findings:,} findings in total"),
        ("Critical findings", f"{critical:,}", "Must be fixed before Mock 1"),
    ]
    if answer_key_comparison is not None:
        ak = answer_key_comparison
        d = ak[ak["TYPE"] == "Defect"]
        e = ak[ak["TYPE"] == "Exclusion"]
        injected, detected = int(d["INJECTED"].sum()), int(d["DETECTED"].sum())
        tiles.append(("Injected defects detected", f"{detected} of {injected}",
                      f"{detected / injected:.0%} of the synthetic answer key; expected exclusions "
                      f"found: {int(e['DETECTED'].sum())} of {int(e['INJECTED'].sum())}"))
    tiles_html = "".join(f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div>'
                         f'<div class="d">{escape(d)}</div></div>' for k, v, d in tiles)

    checks = check_summary.copy()
    checks["_order"] = checks["SEVERITY"].map({"Critical": 0, "High": 1, "Low": 2})
    checks = checks.sort_values(["_order", "RULE_ID"]).drop(columns="_order")
    checks["SEVERITY"] = checks["SEVERITY"].map(_severity)
    checks["RESULT"] = checks["FINDINGS"].map(_status)
    checks["SAMPLE_KEYS"] = checks["SAMPLE_KEYS"].map(lambda s: f'<span class="mono">{escape(s)}</span>')
    checks = checks[["RULE_ID", "SEVERITY", "CHECK", "OBJECT", "CHECKED", "RESULT", "SAMPLE_KEYS"]]
    checks_html = _table(checks, num_cols=("CHECKED",), raw_cols=("SEVERITY", "RESULT", "SAMPLE_KEYS"))

    tb = trial_balance.copy()
    tb["RESULT"] = tb["NET"].map(lambda n: _status(0) if abs(n) < 0.005 else '<span class="warn">✕ Out of balance</span>')
    tb_html = _table(tb, num_cols=("ACCOUNTS", "DEBITS", "CREDITS", "NET"),
                     decimals={"DEBITS": 2, "CREDITS": 2, "NET": 2}, raw_cols=("RESULT",))
    rc = recon.copy()
    rc["RESULT"] = rc["DIFFERENCE"].map(lambda n: _status(0) if abs(n) < 0.005 else '<span class="warn">✕ Difference</span>')
    rc_html = _table(rc, num_cols=("ITEMS", "OPEN_ITEMS_TOTAL", "GL_BALANCE", "DIFFERENCE"),
                     decimals={"OPEN_ITEMS_TOTAL": 2, "GL_BALANCE": 2, "DIFFERENCE": 2},
                     raw_cols=("RESULT",))

    sel_html = _table(selection, num_cols=("RECORDS",))
    man = manifest[["FILE", "EXPECTED", "RECEIVED", "COMPLETE"]].copy()
    man["COMPLETE"] = man["COMPLETE"].map(lambda ok: _status(0) if ok else '<span class="warn">✕ Mismatch</span>')
    man_html = _table(man, num_cols=("EXPECTED", "RECEIVED"), raw_cols=("COMPLETE",))

    ak_html = ""
    if answer_key_comparison is not None:
        ak_html = (
            "<h2>Detection against the answer key</h2>"
            '<p class="sub">The synthetic data comes with a log of every injected defect. '
            "<b>Additional</b> findings are real problems that were not injected on purpose, "
            "for example a duplicate whose name also has extra spaces, or the second element "
            "of a WBS loop.</p>"
            + _table(answer_key_comparison.sort_values(["TYPE", "RULE_ID"]),
                     num_cols=("INJECTED", "DETECTED", "ADDITIONAL"))
        )

    sections = []
    for title, df in field_profile.groupby("TABLE", sort=False):
        fp = df.copy()
        fp["FILL_RATE"] = [_meter(r, f, n) for r, f, n in zip(fp["FILL_RATE"], fp["FILLED"], fp["ROWS"])]
        fp["PII"] = fp["PII"].map(lambda p: "masked" if p else "")
        fp = fp[["COLUMN", "TYPE", "FILL_RATE", "DISTINCT", "MIN", "MAX", "TOP_VALUES", "TOP_PATTERNS", "PII"]]
        rows = int(df["ROWS"].iloc[0])
        sections.append(
            f"<details><summary>{escape(title)} <span>· {rows:,} records · "
            f"{escape(table_titles.get(title, ''))}</span></summary>"
            + _table(fp, num_cols=("DISTINCT",), raw_cols=("FILL_RATE",)) + "</details>")

    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Data Profiling Report – Cascade Industrial ECC Extracts</title>
<style>{CSS}</style></head>
<body><main>
<h1>Data Profiling Report</h1>
<p class="sub">Cascade Industrial Corp. <i>(fictional)</i> · SAP ECC → S/4HANA · FI, CO, PS and Business Partner extracts · generated {generated}</p>
<div class="tiles">{tiles_html}</div>

<h2>Findings by rule</h2>
<p class="sub">Each check enforces a rule in <code>docs/02_functional_spec.md</code>. Full record lists are in <code>check_findings.csv</code>.</p>
{checks_html}

<h2>Financial checks</h2>
<p class="sub">Trial balance per company code (debits must equal credits) – rule TB-001.</p>
{tb_html}
<p class="sub" style="margin-top:16px">Reconciliation accounts vs open-item subledgers, in local currency – rule TB-002.</p>
{rc_html}

<h2>Selection preview</h2>
<p class="sub">Records the selection rules will exclude. These go to the business for sign-off (REQ-024).</p>
{sel_html}
{ak_html}

<h2>Extract completeness</h2>
<p class="sub">Record counts received vs the extraction manifest – REQ-002.</p>
{man_html}

<h2>Field profiles</h2>
<p class="sub">Patterns: 9 = digit, A = upper-case letter, a = lower-case letter. Personal data is masked: only counts, lengths and patterns are shown.</p>
{''.join(sections)}

<footer>All data is synthetic and the client is fictional. Generated by <code>python -m src.profiling.run_profiling</code>.</footer>
</main></body></html>"""
