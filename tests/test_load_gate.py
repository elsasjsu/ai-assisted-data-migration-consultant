"""Tests for the mapping gate: lineage matches the real load output, and strict mode
blocks any load that copies a field without an approved mapping."""

import pandas as pd
import pytest

from src.data_generation.generate_sap_data import generate, write
from src.load.lineage import LINEAGE
from src.load.mapping_gate import MODE_ENV, MappingNotApproved, coverage, mode_from_env
from src.load.run_load import prepare, run
from src.mapping.catalog import load_answer_key, load_dictionary


@pytest.fixture(scope="module")
def extracts(tmp_path_factory):
    base = tmp_path_factory.mktemp("gate")
    tables, issues = generate(seed=42)
    write(tables, issues, raw_dir=base / "raw", truth_dir=base / "truth")
    return base


@pytest.fixture(scope="module")
def prepared(extracts):
    return prepare(extracts / "raw", approved_path=extracts / "none.csv")


def _in_scope_copies():
    dictionary = load_dictionary()
    scope = set(zip(dictionary.TABLE, dictionary.FIELD))
    rows = []
    for file, column, source, how in LINEAGE:
        if how == "copy":
            table, field = source.split(".")
            if (table, field) in scope:
                rows.append((table, field, file, column))
    return rows


def _write_approvals(path, rows):
    pd.DataFrame([{"SOURCE_TABLE": t, "SOURCE_FIELD": f, "TARGET_FILE": tf, "TARGET_FIELD": tc,
                   "APPROVED_BY": "test fixture", "APPROVED_AT": "2026-12-15T00:00:00+00:00"}
                  for t, f, tf, tc in rows],
                 columns=["SOURCE_TABLE", "SOURCE_FIELD", "TARGET_FILE", "TARGET_FIELD",
                          "APPROVED_BY", "APPROVED_AT"]).to_csv(path, index=False)


def test_lineage_matches_the_columns_the_load_really_produces(prepared):
    declared = {}
    for file, column, _, _ in LINEAGE:
        declared.setdefault(file, set()).add(column)
    for file, df in prepared["files"].items():
        assert declared.get(file, set()) == set(df.columns), file
    assert set(declared) == set(prepared["files"])


def test_every_in_scope_copy_is_one_the_consultant_answer_key_covers(prepared):
    key = {(r.SOURCE_TABLE, r.SOURCE_FIELD, r.TARGET_FILE, r.TARGET_FIELD)
           for r in load_answer_key().itertuples()}
    for row in _in_scope_copies():
        assert row in key, f"{row} is copied but has no answer-key entry"


def test_report_mode_writes_files_and_flags_unapproved(extracts, tmp_path):
    load_dir = tmp_path / "load"
    result = run(extracts / "raw", load_dir, approved_path=tmp_path / "none.csv", mode="report")
    assert (load_dir / "01_cost_centers.csv").exists()
    cov = pd.read_csv(load_dir / "mapping_coverage.csv", dtype=str, keep_default_na=False)
    assert (cov.STATUS == "NOT APPROVED").sum() == len(_in_scope_copies())
    assert set(cov.STATUS) <= {"APPROVED", "NOT APPROVED", "OUT OF SCOPE", "VALUE MAP", "RULE"}
    assert result["coverage"].shape[0] == len(cov)


def test_strict_mode_writes_nothing_while_a_copy_is_unapproved(extracts, tmp_path):
    load_dir = tmp_path / "load"
    with pytest.raises(MappingNotApproved) as err:
        run(extracts / "raw", load_dir, approved_path=tmp_path / "none.csv", mode="strict")
    assert "01_cost_centers.CONTROLLING_AREA (not approved)" in str(err.value)
    assert not load_dir.exists() or not any(load_dir.glob("*.csv"))


def test_strict_mode_loads_once_every_in_scope_copy_is_approved(extracts, tmp_path):
    approvals = tmp_path / "approved.csv"
    _write_approvals(approvals, _in_scope_copies())
    load_dir = tmp_path / "load"
    run(extracts / "raw", load_dir, approved_path=approvals, mode="strict")
    cov = pd.read_csv(load_dir / "mapping_coverage.csv", dtype=str, keep_default_na=False)
    assert (cov.STATUS == "APPROVED").sum() == len(_in_scope_copies())
    assert (cov.STATUS == "NOT APPROVED").sum() == 0


def test_changing_a_target_breaks_the_approval_of_that_column(extracts, tmp_path):
    approvals_rows = _in_scope_copies()
    table, field, file, column = approvals_rows[0]
    changed = [(table, field, file, "SOMETHING_ELSE")] + approvals_rows[1:]
    approvals = tmp_path / "approved.csv"
    _write_approvals(approvals, changed)
    cov = coverage(approvals)
    row = cov[(cov.FILE == file) & (cov.COLUMN == column)].iloc[0]
    assert row.STATUS == "NOT APPROVED"
    with pytest.raises(MappingNotApproved, match=f"{file}.{column}"):
        run(extracts / "raw", tmp_path / "load", approved_path=approvals, mode="strict")


def test_mode_must_be_known(monkeypatch):
    monkeypatch.setenv(MODE_ENV, "bogus")
    with pytest.raises(ValueError):
        mode_from_env()
    monkeypatch.delenv(MODE_ENV)
    assert mode_from_env() == "report"


def _approvals_with(tmp_path, overrides, drop=()):
    """All in-scope copies approved from their declared source, except the ones in
    `drop` (by target), and with the extra (table, field, file, column) rows in `overrides`."""
    rows = [r for r in _in_scope_copies() if (r[2], r[3]) not in drop]
    rows += overrides
    path = tmp_path / "approved.csv"
    _write_approvals(path, rows)
    return path


def test_an_approved_source_changes_the_loaded_value(extracts, tmp_path):
    approvals = _approvals_with(
        tmp_path,
        overrides=[("BSID", "WAERS", "08_ar_open_items", "ITEM_TEXT")],
        drop={("08_ar_open_items", "ITEM_TEXT")})
    load_dir = tmp_path / "load"
    run(extracts / "raw", load_dir, approved_path=approvals, mode="strict")
    loaded = pd.read_csv(load_dir / "08_ar_open_items.csv", dtype=str, keep_default_na=False)
    raw = pd.read_csv(extracts / "raw" / "BSID_ar_open_items.csv", dtype=str, keep_default_na=False)
    assert set(loaded["ITEM_TEXT"]) <= set(raw["WAERS"])


def test_approval_from_another_sap_table_does_not_count(tmp_path):
    approvals = _approvals_with(
        tmp_path,
        overrides=[("BSIK", "SGTXT", "08_ar_open_items", "ITEM_TEXT")],
        drop={("08_ar_open_items", "ITEM_TEXT")})
    row = coverage(approvals).query("FILE == '08_ar_open_items' and COLUMN == 'ITEM_TEXT'").iloc[0]
    assert row.STATUS == "NOT APPROVED" and row.EFFECTIVE == "SGTXT"


def test_two_approvals_for_one_column_are_a_conflict(extracts, tmp_path):
    approvals = _approvals_with(
        tmp_path,
        overrides=[("BSID", "WAERS", "08_ar_open_items", "ITEM_TEXT")])
    row = coverage(approvals).query("FILE == '08_ar_open_items' and COLUMN == 'ITEM_TEXT'").iloc[0]
    assert row.STATUS == "CONFLICT" and row.EFFECTIVE == "SGTXT"
    with pytest.raises(MappingNotApproved, match="08_ar_open_items.ITEM_TEXT"):
        run(extracts / "raw", tmp_path / "load", approved_path=approvals, mode="strict")


def test_a_record_key_cannot_be_moved_to_another_field(extracts, tmp_path):
    approvals = _approvals_with(
        tmp_path,
        overrides=[("KNA1", "NAME1", "03_bp_customers_general", "LEGACY_CUSTOMER")],
        drop={("03_bp_customers_general", "LEGACY_CUSTOMER")})
    row = coverage(approvals).query("FILE == '03_bp_customers_general' and COLUMN == 'LEGACY_CUSTOMER'").iloc[0]
    assert row.STATUS == "KEY MISMATCH" and row.EFFECTIVE == "KUNNR"
    with pytest.raises(MappingNotApproved):
        run(extracts / "raw", tmp_path / "load", approved_path=approvals, mode="strict")
