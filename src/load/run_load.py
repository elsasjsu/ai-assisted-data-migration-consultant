"""
Build the load files.

Usage (from the repository root):
    python -m src.load.run_load

Runs cleansing and validation in memory (same code as `make validate`), then writes
to data/load/:
    01_cost_centers.csv ... 09_ap_open_items.csv   load files, numbered in load order
    xref_business_partners.csv                      legacy customer/vendor -> new BP number
    rejected_records.csv                            records not loaded, with the reason
    load_manifest.csv                               sequence, file, object, record count
    mapping_coverage.csv                            per column: approved, not approved, rule, value map

Mapping gate (src/load/mapping_gate.py): LOAD_MAPPING_GATE=report (default) writes the files
and flags unapproved mappings; LOAD_MAPPING_GATE=strict writes nothing while any copied
in-scope field has no approved mapping.
"""

from __future__ import annotations

from pathlib import Path

from src.cleansing.cleanse import cleanse
from src.load.load_files import build_load_files, manifest
from src.load.mapping_gate import APPROVED_CSV, coverage, effective_sources, gate, mode_from_env
from src.profiling.checks import run_checks, run_selection_preview
from src.profiling.loader import PROJECT_ROOT, RAW_DIR, load_extracts, load_value_maps
from src.validation.readiness import assign_findings, record_status

LOAD_DIR = PROJECT_ROOT / "data" / "load"


def prepare(raw_dir: Path = RAW_DIR, approved_path: Path = APPROVED_CSV) -> dict:
    raw = load_extracts(raw_dir)
    value_maps = load_value_maps()
    cleansed, changes = cleanse(raw)
    _, findings = run_checks(cleansed, value_maps)
    _, excluded = run_selection_preview(cleansed, value_maps)
    status = record_status(cleansed, assign_findings(findings, cleansed), excluded)
    cov = coverage(approved_path)
    sources = effective_sources(cov)
    files, xref, rejected = build_load_files(cleansed, status, value_maps, sources)
    return {"raw": raw, "cleansed": cleansed, "changes": changes, "status": status,
            "value_maps": value_maps, "files": files, "xref": xref, "rejected": rejected,
            "manifest": manifest(files), "coverage": cov, "sources": sources}


def write(result: dict, load_dir: Path = LOAD_DIR) -> None:
    load_dir.mkdir(parents=True, exist_ok=True)
    for name, df in result["files"].items():
        df.to_csv(load_dir / f"{name}.csv", index=False)
    result["xref"].to_csv(load_dir / "xref_business_partners.csv", index=False)
    result["rejected"].to_csv(load_dir / "rejected_records.csv", index=False)
    result["manifest"].to_csv(load_dir / "load_manifest.csv", index=False)
    result["coverage"].to_csv(load_dir / "mapping_coverage.csv", index=False)


def run(raw_dir: Path = RAW_DIR, load_dir: Path = LOAD_DIR, approved_path: Path = APPROVED_CSV,
        mode: str | None = None) -> dict:
    result = prepare(raw_dir, approved_path)
    gate(result["coverage"], mode or mode_from_env())   # raises before any file is written
    write(result, load_dir)
    return result


def main() -> None:
    result = run()
    print(f"Load files written to {LOAD_DIR.relative_to(PROJECT_ROOT)}/ in load order:")
    for _, m in result["manifest"].iterrows():
        print(f"  {m['SEQUENCE']:>2}. {m['FILE']:<36}{m['RECORDS']:>6,} records")
    print(f"Business Partner cross-reference: {len(result['xref']):,} entries")
    print(f"Rejected (not ready): {len(result['rejected']):,} records -> rejected_records.csv")
    counts = result["coverage"]["STATUS"].value_counts()
    print(f"Mapping gate ({mode_from_env()}): " + ", ".join(
        f"{label.lower()} {counts.get(label, 0)}" for label in
        ["APPROVED", "NOT APPROVED", "CONFLICT", "KEY MISMATCH", "OUT OF SCOPE", "VALUE MAP", "RULE"])
        + " -> mapping_coverage.csv")


if __name__ == "__main__":
    main()
