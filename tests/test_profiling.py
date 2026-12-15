"""Tests for the profiling module: detection, privacy, and traceability to the spec."""

import json
import re
from pathlib import Path

import pandas as pd
import pytest

from src.data_generation.generate_sap_data import generate, write
from src.profiling.checks import SEVERITY, normalize_name, wbs_loops
from src.profiling.field_profile import pattern
from src.profiling.run_profiling import run

SPEC = Path(__file__).resolve().parents[1] / "docs" / "02_functional_spec.md"


@pytest.fixture(scope="module")
def profiled(tmp_path_factory):
    base = tmp_path_factory.mktemp("profiling")
    tables, issues = generate(seed=42)
    write(tables, issues, raw_dir=base / "raw", truth_dir=base / "truth")
    result = run(raw_dir=base / "raw", out_dir=base / "out",
                 answer_key=base / "truth" / "injected_issues.csv")
    return base, tables, result


def test_every_injected_defect_is_detected(profiled):
    _, _, result = profiled
    comp = result["comparison"]
    defects = comp[comp["TYPE"] == "Defect"]
    missed = defects[defects["DETECTED"] < defects["INJECTED"]]
    assert missed.empty, missed.to_string()


def test_selection_preview_matches_expected_exclusions(profiled):
    _, _, result = profiled
    comp = result["comparison"]
    excl = comp[comp["TYPE"] == "Exclusion"]
    assert (excl["DETECTED"] == excl["INJECTED"]).all()
    assert (excl["ADDITIONAL"] == 0).all()


def test_manifest_is_complete(profiled):
    _, _, result = profiled
    assert result["manifest"]["COMPLETE"].all()


def test_outputs_are_written(profiled):
    base, _, _ = profiled
    for name in ("profiling_report.html", "field_profile.csv", "check_summary.csv",
                 "check_findings.csv", "selection_preview.csv", "profile_summary.json"):
        assert (base / "out" / name).exists(), name
    html = (base / "out" / "profiling_report.html").read_text(encoding="utf-8")
    assert "Data Profiling Report" in html and "TB-002" in html


def test_ai_profile_contains_no_personal_data(profiled):
    base, tables, _ = profiled
    text = (base / "out" / "profile_summary.json").read_text(encoding="utf-8")
    json.loads(text)
    kna1, lfa1 = tables["KNA1_customers"], tables["LFA1_vendors"]
    samples = (list(kna1["NAME1"].head(50)) + list(kna1["SMTP_ADDR"].head(50))
               + list(lfa1["STCD1"].head(50)) + list(lfa1["NAME1"].head(50)))
    leaked = [s for s in samples if s and s in text]
    assert not leaked, leaked[:5]


def test_every_check_rule_exists_in_spec_with_same_severity():
    spec = SPEC.read_text(encoding="utf-8")
    for rule, severity in SEVERITY.items():
        row = re.search(rf"^\| {rule} \|.*$", spec, flags=re.MULTILINE)
        assert row, f"{rule} missing from spec"
        assert f"| {severity} |" in row.group(0), f"{rule} severity differs from spec"


def test_normalize_name_ignores_case_punctuation_and_legal_form():
    assert normalize_name("Apex Supply Inc.") == normalize_name("APEX SUPPLY INCORPORATED")
    assert normalize_name("Atlas Metals GmbH") == normalize_name("Atlas  Metals G.m.b.H.")
    assert normalize_name("Atlas Metals GmbH") != normalize_name("Atlas Valves GmbH")


def test_wbs_loop_detection():
    prps = pd.DataFrame({"POSID": ["A", "A.1", "A.1.1", "B"],
                         "PARENT": ["", "A.1.1", "A.1", ""]})
    found = set(wbs_loops({"prps": prps})["RECORD_KEY"])
    assert found == {"A.1", "A.1.1"}


def test_pattern():
    assert pattern("M5V 2T6") == "A9A 9A9"
    assert pattern("DE123") == "AA999"
    assert pattern("ab-1") == "aa-9"
