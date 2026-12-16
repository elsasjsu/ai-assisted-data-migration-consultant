"""Tests for cleansing, validation, readiness and the remediation workbook."""

import hashlib

import pytest
from openpyxl import load_workbook

from src.data_generation.generate_sap_data import generate, write
from src.profiling.checks import SEVERITY
from src.validation.readiness import DEPENDENCY, EXCLUDED, ISSUES, NOT_READY, READY
from src.validation.rules import rule_catalog
from src.validation.run_validation import run

AUTO_FIX_RULES = {"CC-001", "BP-001", "BP-009", "GL-003", "OI-004"}


def _digest(folder):
    return {p.name: hashlib.md5(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.csv"))}


@pytest.fixture(scope="module")
def validated(tmp_path_factory):
    base = tmp_path_factory.mktemp("validation")
    tables, issues = generate(seed=42)
    write(tables, issues, raw_dir=base / "raw", truth_dir=base / "truth")
    before = _digest(base / "raw")
    result = run(raw_dir=base / "raw", out_dir=base / "out", cleansed_dir=base / "cleansed",
                 answer_key=base / "truth" / "injected_issues.csv")
    return base, before, result


def test_raw_extracts_are_never_modified(validated):
    base, before, _ = validated
    assert _digest(base / "raw") == before


def test_every_injected_defect_is_fixed_or_in_the_workbook(validated):
    _, _, result = validated
    handling = result["handling"]
    assert (handling["NOT_HANDLED"] == 0).all(), handling[handling["NOT_HANDLED"] > 0]


def test_auto_fix_rules_leave_no_findings(validated):
    _, _, result = validated
    assert not AUTO_FIX_RULES & set(result["findings"]["RULE_ID"])
    assert set(result["changes"]["RULE_ID"]) == AUTO_FIX_RULES


def test_change_log_has_before_and_after(validated):
    _, _, result = validated
    changes = result["changes"]
    updated = changes[changes["CHANGE"] == "UPDATED"]
    assert (updated["BEFORE"] != updated["AFTER"]).all()


def test_findings_decrease_after_cleansing(validated):
    _, _, result = validated
    m = result["metrics"]
    assert m["findings_after"] == m["findings_before"] - m["auto_fixes"]
    assert m["critical_after"] < m["critical_before"]


def test_every_record_has_exactly_one_status(validated):
    _, _, result = validated
    status = result["status"]
    assert not status.duplicated(["OBJECT", "RECORD_KEY"]).any()
    assert set(status["STATUS"]) <= {READY, ISSUES, NOT_READY, DEPENDENCY, EXCLUDED}


def test_open_items_of_blocked_partners_are_not_loadable(validated):
    base, _, result = validated
    import pandas as pd
    status = result["status"]
    look = dict(zip(zip(status["OBJECT"], status["RECORD_KEY"]), status["STATUS"]))
    bsid = pd.read_csv(base / "cleansed" / "BSID_ar_open_items.csv", dtype=str, keep_default_na=False)
    for _, it in bsid.iterrows():
        if look.get(("Customers", it["KUNNR"])) in (NOT_READY, EXCLUDED):
            key = f"{it['BUKRS']}/{it['BELNR']}/{it['GJAHR']}/{it['BUZEI']}"
            assert look[("AR open items", key)] in (NOT_READY, DEPENDENCY)


def test_critical_findings_mean_not_ready(validated):
    _, _, result = validated
    status = result["status"]
    critical = status[status["WORST_SEVERITY"] == "Critical"]
    assert (critical["STATUS"].isin([NOT_READY, EXCLUDED])).all()


def test_workbook_structure_and_formulas(validated):
    base, _, result = validated
    wb = load_workbook(base / "out" / "remediation_workbook.xlsx")
    for name in ("How to use", "Summary", "BP findings", "CO-GL findings", "PS findings",
                 "Open item findings", "Financial findings", "Exclusions", "Auto-fixes",
                 "Record status", "Rules"):
        assert name in wb.sheetnames
    finding_rows = sum(wb[n].max_row - 1 for n in ("BP findings", "CO-GL findings", "PS findings",
                                                   "Open item findings", "Financial findings"))
    assert finding_rows == len(result["findings"])
    summary_formulas = [c.value for row in wb["Summary"].iter_rows() for c in row
                        if isinstance(c.value, str) and c.value.startswith("=")]
    assert len(summary_formulas) > 50
    assert wb["BP findings"].data_validations.dataValidation  # Status dropdown


def test_rule_catalog_is_read_from_spec_and_matches_checks():
    catalog = rule_catalog()
    assert len(catalog) == len(SEVERITY)
    for rule, severity in SEVERITY.items():
        assert catalog.at[rule, "SEVERITY"] == severity
        assert catalog.at[rule, "SUGGESTED_FIX"]
