"""Tests for the load files, cross-reference and reconciliation checks."""

import pandas as pd
import pytest

from src.data_generation.generate_sap_data import generate, write
from src.load.load_files import SEQUENCE
from src.reconciliation.run_reconciliation import run


@pytest.fixture(scope="module")
def reconciled(tmp_path_factory):
    base = tmp_path_factory.mktemp("reconciliation")
    tables, issues = generate(seed=42)
    write(tables, issues, raw_dir=base / "raw", truth_dir=base / "truth")
    return base, run(raw_dir=base / "raw", load_dir=base / "load", out_dir=base / "out")


def test_load_files_are_written_in_sequence(reconciled):
    base, _ = reconciled
    manifest = pd.read_csv(base / "load" / "load_manifest.csv")
    assert list(manifest["SEQUENCE"]) == sorted(manifest["SEQUENCE"])
    for _, name, _, _ in SEQUENCE:
        assert (base / "load" / f"{name}.csv").exists(), name


def test_every_extracted_record_is_accounted_for(reconciled):
    _, res = reconciled
    assert (res["rc001"]["UNEXPLAINED"] == 0).all(), res["rc001"]


def test_all_keys_and_references_resolve(reconciled):
    _, res = reconciled
    assert (res["rc002"]["FAILURES"] == 0).all(), res["rc002"][res["rc002"]["FAILURES"] > 0]


def test_loaded_field_values_match_source(reconciled):
    _, res = reconciled
    assert (res["rc003"]["MISMATCHES"] == 0).all()


def test_cross_reference_is_one_to_one(reconciled):
    _, res = reconciled
    xref = res["load"]["xref"]
    assert xref["LEGACY_ID"].is_unique and xref["BP_NUMBER"].is_unique
    loaded = (len(res["load"]["files"]["03_bp_customers_general"])
              + len(res["load"]["files"]["04_bp_vendors_general"]))
    assert len(xref) == loaded


def test_only_ready_records_are_loaded(reconciled):
    _, res = reconciled
    rejected = set(res["load"]["rejected"]["RECORD_KEY"])
    ar = res["load"]["files"]["08_ar_open_items"]
    assert not rejected & set(ar["LEGACY_DOCUMENT"])
    assert (ar["OFFSET_ACCOUNT"] == "199999").all()
    assert (ar["POSTING_DATE"] == "2026-12-31").all()


def test_injected_gl_vs_subledger_difference_is_reported_as_unexplained(reconciled):
    _, res = reconciled
    fin = res["rc004"]
    unexplained = fin[fin["RESULT"] == "UNEXPLAINED DIFFERENCE"]
    assert list(zip(unexplained["COMPANY_CODE"], unexplained["LEDGER"])) == [("2000", "AR")]
    assert unexplained["GL_VS_SUBLEDGER"].iloc[0] == 1250.00


def test_rc004_explains_every_difference(reconciled):
    _, res = reconciled
    fin = res["rc004"]
    assert ((fin["NOT_LOADED"] + fin["GL_VS_SUBLEDGER"] - fin["DIFFERENCE"]).abs() < 0.01).all()


def test_clearing_balance_is_fully_explained(reconciled):
    _, res = reconciled
    c = res["rc005"]
    explained = c["DUE_TO_OPEN_ITEMS_NOT_LOADED"] + c["DUE_TO_TRIAL_BALANCE_GAP"]
    assert ((c["CLEARING_BALANCE"] - explained).abs() < 0.01).all()
    gap = dict(zip(c["COMPANY_CODE"], c["DUE_TO_TRIAL_BALANCE_GAP"].abs() > 0.005))
    assert gap == {"1000": False, "2000": False, "3000": True}  # TB-001 injected in 3000


def test_cost_elements_become_gl_accounts(reconciled):
    _, res = reconciled
    gl = res["load"]["files"]["02_gl_accounts"]
    assert set(gl.loc[gl["GL_ACCOUNT_TYPE"] == "S", "GL_ACCOUNT"]) == {"940000", "960000"}
    assert "630000" not in set(gl["GL_ACCOUNT"])  # GL-004: not ready, not loaded


def test_finance_sign_off_is_blocked(reconciled):
    _, res = reconciled
    assert res["metrics"]["finance_sign_off"] is False
