"""Tests for the synthetic SAP data generator and its answer key."""

import re
from pathlib import Path

import pandas as pd
import pytest

from src.data_generation.generate_sap_data import (
    AP_RECON, AR_RECON, CUTOVER, generate, signed_local, total_defect_counts,
)

SPEC = Path(__file__).resolve().parents[1] / "docs" / "02_functional_spec.md"
RULE_ID = re.compile(r"\b(?:SEL|CC|GL|TB|BP|PS|OI|TR|RC)-\d{3}\b")


@pytest.fixture(scope="module")
def data():
    tables, issues = generate(seed=42)
    return tables, issues


def defects(issues, rule):
    return issues[(issues["CATEGORY"] == "DEFECT") & (issues["RULE_ID"] == rule)]


def test_same_seed_gives_identical_data():
    a_tables, a_issues = generate(seed=7)
    b_tables, b_issues = generate(seed=7)
    for name in a_tables:
        pd.testing.assert_frame_equal(a_tables[name], b_tables[name])
    pd.testing.assert_frame_equal(a_issues, b_issues)


def test_every_logged_rule_is_in_the_functional_spec(data):
    _, issues = data
    spec_rules = set(RULE_ID.findall(SPEC.read_text(encoding="utf-8")))
    assert set(issues["RULE_ID"]) <= spec_rules


def test_defect_counts_match_configuration(data):
    _, issues = data
    logged = issues[issues["CATEGORY"] == "DEFECT"]["RULE_ID"].value_counts().to_dict()
    for rule, expected in total_defect_counts().items():
        assert logged.get(rule, 0) == expected, rule


def test_issue_ids_are_unique(data):
    _, issues = data
    assert issues["ISSUE_ID"].is_unique


def test_trial_balance_nets_to_zero_except_injected_company_code(data):
    tables, _ = data
    totals = tables["GL_BALANCES_cutover"].groupby("RBUKRS")["HSLVT"].sum().round(2)
    assert totals["1000"] == 0
    assert totals["2000"] == 0
    assert totals["3000"] != 0  # TB-001: a balance row is missing


def test_recon_accounts_match_subledger_except_injected_variance(data):
    tables, _ = data
    gl = tables["GL_BALANCES_cutover"].set_index(["RBUKRS", "RACCT"])["HSLVT"]
    for ledger, account in (("BSID_ar_open_items", AR_RECON), ("BSIK_ap_open_items", AP_RECON)):
        items = tables[ledger]
        sub = signed_local(items).groupby(items["BUKRS"]).sum().round(2)
        for bukrs in ("1000", "3000"):
            assert round(gl[(bukrs, account)], 2) == sub[bukrs]
    ar = tables["BSID_ar_open_items"]
    ar_2000 = round(signed_local(ar[ar["BUKRS"] == "2000"]).sum(), 2)
    assert round(gl[("2000", AR_RECON)] - ar_2000, 2) == 1250.00  # TB-002


def test_orphan_open_items_reference_missing_partners(data):
    tables, issues = data
    customers = set(tables["KNA1_customers"]["KUNNR"])
    ar = tables["BSID_ar_open_items"]
    orphans = set(ar.loc[~ar["KUNNR"].isin(customers), "KUNNR"])
    logged = defects(issues, "OI-001")
    assert len(orphans) == (logged["SOURCE_TABLE"] == "BSID").sum()


def test_open_item_dates_after_cutover_are_all_logged(data):
    tables, issues = data
    late = sum((t["BUDAT"] > CUTOVER.isoformat()).sum()
               for t in (tables["BSID_ar_open_items"], tables["BSIK_ap_open_items"]))
    assert late == len(defects(issues, "OI-002"))


def test_settlement_percentages_are_100_except_injected(data):
    tables, issues = data
    totals = tables["COBRB_settlement_rules"].groupby("POSID")["PROZS"].sum()
    wrong = set(totals[totals.round(2) != 100].index)
    assert wrong == set(defects(issues, "PS-006")["RECORD_KEY"])


def test_wbs_without_project_are_all_logged(data):
    tables, issues = data
    projects = set(tables["PROJ_projects"]["PSPID"])
    wbs = tables["PRPS_wbs_elements"]
    orphan = set(wbs.loc[~wbs["PSPHI"].isin(projects), "POSID"])
    assert orphan == set(defects(issues, "PS-001")["RECORD_KEY"])


def test_wbs_hierarchy_contains_the_injected_loop(data):
    tables, issues = data
    parent = dict(zip(tables["PRPS_wbs_elements"]["POSID"], tables["PRPS_wbs_elements"]["PARENT"]))
    loops = set()
    for start in parent:
        seen, node = set(), start
        while node in parent and parent[node] and node not in seen:
            seen.add(node)
            node = parent[node]
        if node in seen:
            loops.add(start)
    loop_rows = defects(issues, "PS-002")
    loop_rows = loop_rows[loop_rows["DESCRIPTION"].str.startswith("Hierarchy loop")]
    assert len(loop_rows) == 1
    assert loop_rows["RECORD_KEY"].iloc[0] in loops


def test_postal_code_defects_fail_the_country_format(data):
    tables, issues = data
    patterns = {"US": r"^\d{5}$", "DE": r"^\d{5}$", "IN": r"^\d{6}$",
                "CA": r"^[A-Z]\d[A-Z] \d[A-Z]\d$"}
    for table, key in (("KNA1_customers", "KUNNR"), ("LFA1_vendors", "LIFNR")):
        df = tables[table].drop_duplicates(key)
        bad = {k for k, c, p in zip(df[key], df["LAND1"], df["PSTLZ"])
               if not re.match(patterns[c], str(p))}
        logged = set(defects(issues, "BP-003")["RECORD_KEY"])
        assert bad <= logged


def test_defects_are_never_placed_on_excluded_records(data):
    _, issues = data
    excluded = set(issues.loc[issues["CATEGORY"] == "EXCLUSION", "RECORD_KEY"])
    partner_defects = issues[(issues["CATEGORY"] == "DEFECT")
                             & issues["SOURCE_TABLE"].isin(["KNA1", "LFA1"])]
    assert not excluded & set(partner_defects["RECORD_KEY"])


def test_manifest_counts_match_files(tmp_path):
    from src.data_generation.generate_sap_data import write
    tables, issues = generate(seed=1)
    write(tables, issues, raw_dir=tmp_path / "raw", truth_dir=tmp_path / "truth")
    manifest = pd.read_csv(tmp_path / "raw" / "extract_manifest.csv")
    for _, row in manifest.iterrows():
        assert len(pd.read_csv(tmp_path / "raw" / row["FILE"])) == row["RECORD_COUNT"]
    assert (tmp_path / "truth" / "injected_issues.csv").exists()
