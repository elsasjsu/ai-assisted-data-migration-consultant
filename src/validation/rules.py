"""Rule catalog read directly from the functional spec, so the spec stays the
single source of truth for severity and action. Owners and suggested fixes are
added here for the remediation workbook."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import pandas as pd

SPEC = Path(__file__).resolve().parents[2] / "docs" / "02_functional_spec.md"
ROW = re.compile(r"^\| ((?:CC|GL|TB|BP|PS|OI)-\d{3}) \| (.+?) \| (Critical|High|Low) \| ([A-Z-]+)(.*?) \|$",
                 re.MULTILINE)

OWNERS = {
    "CC": "Cost accounting (CO)", "GL": "General ledger (FI)", "TB": "Finance controller",
    "BP": "AR/AP master data owner", "PS": "Project controller (PS)", "OI": "AR/AP accountant",
}

SUGGESTED_FIX = {
    "CC-001": "Removed automatically; confirm the cost center exists once in the source.",
    "CC-002": "Assign the correct profit center to the cost center in ECC (KS02).",
    "CC-003": "Confirm whether the company code is in scope; if not, exclude the cost center.",
    "CC-004": "Extend the cost center validity, or move the WBS / settlement reference to an active cost center.",
    "CC-005": "Enter the person responsible.",
    "GL-001": "Create the GL account in the company code, or reclassify the balance before cutover.",
    "GL-002": "Change the reconciliation account in the customer/vendor company code data to 140000 (AR) or 160000 (AP).",
    "GL-003": "Filled automatically from the chart of accounts; confirm the text.",
    "GL-004": "Create the matching GL account (S/4HANA merges cost elements into GL accounts).",
    "TB-001": "Request a complete re-extract of GL balances for the company code before the mock load.",
    "TB-002": "Reconcile the difference with Finance: find postings to the reconciliation account without open items.",
    "BP-001": "Removed automatically; check the extraction join that created the duplicate.",
    "BP-002": "Decide whether to merge with the original account; if yes, block the duplicate and move open items.",
    "BP-003": "Correct the postal code to the country format.",
    "BP-004": "Correct or remove the e-mail address.",
    "BP-005": "Enter payment terms in the company code data.",
    "BP-006": "Map the legacy payment terms in config/value_maps/payment_terms.csv, or correct the source value.",
    "BP-007": "Decide: clear the open items and exclude, or remove the deletion flag and migrate.",
    "BP-008": "Map the account group in config/value_maps/account_groups.csv, or correct the source value.",
    "BP-009": "Trimmed automatically; no action needed.",
    "BP-010": "Enter the tax number (VAT / GSTIN).",
    "PS-001": "Assign the WBS element to its correct project or remove it from the extract.",
    "PS-002": "Correct the parent WBS element so the hierarchy has one root and no loops.",
    "PS-003": "Align the WBS company code with the project definition.",
    "PS-004": "Assign an active responsible cost center.",
    "PS-005": "Change the settlement receiver to an active cost center.",
    "PS-006": "Correct the settlement percentages so they total 100%.",
    "PS-007": "Create a settlement rule for the WBS element.",
    "PS-008": "Map the legacy project profile in config/value_maps/project_profiles.csv.",
    "OI-001": "Find the missing customer/vendor in the source or clear the item before cutover.",
    "OI-002": "Check the extract selection; items posted after cutover must not be migrated.",
    "OI-003": "Enter the document currency.",
    "OI-004": "Defaulted automatically to the document date; confirm with AR/AP.",
    "OI-005": "Align the item's reconciliation account with the customer/vendor master.",
    "OI-006": "Investigate the duplicate document key in the source.",
}


@lru_cache(maxsize=1)
def rule_catalog(spec_path: Path = SPEC) -> pd.DataFrame:
    rows = []
    for rule, text, severity, action, _rest in ROW.findall(spec_path.read_text(encoding="utf-8")):
        rows.append({"RULE_ID": rule, "RULE": text.replace("`", ""), "SEVERITY": severity,
                     "ACTION": action, "OWNER": OWNERS[rule[:2]],
                     "SUGGESTED_FIX": SUGGESTED_FIX.get(rule, "")})
    return pd.DataFrame(rows).drop_duplicates("RULE_ID").set_index("RULE_ID", drop=False)
