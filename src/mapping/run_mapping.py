"""Run the mapping assistant, or record the consultant's decisions.

    python -m src.mapping.run_mapping suggest   # writes the review queue, the evaluation and an audit entry
    python -m src.mapping.run_mapping apply     # reads config/mapping/decisions.csv

The suggester never sees the answer key. It is used only to measure the suggestions
against the synthetic mapping truth, the same way the defect answer key is used.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from src.mapping.catalog import (CONFIG_DIR, PROFILE_CSV, PROJECT_ROOT, build_sources,
                                 load_answer_key, load_dictionary, load_targets)
from src.mapping.review import AuditLog, DecisionError, apply_decisions, build_queue
from src.mapping.suggest import NO_TARGET, Run, llm_from_env, suggest_all

REPORT_DIR = PROJECT_ROOT / "reports" / "mapping"
AUDIT_LOG = REPORT_DIR / "audit_log.jsonl"
QUEUE_CSV = REPORT_DIR / "review_queue.csv"
DECISIONS_CSV = CONFIG_DIR / "decisions.csv"
APPROVED_CSV = CONFIG_DIR / "approved_mappings.csv"


def evaluate(run: Run, key: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    by_source = {(s.table, s.field): s for s in run.suggestions}
    rows = []
    for k in key.itertuples():
        s = by_source.get((k.SOURCE_TABLE, k.SOURCE_FIELD))
        suggested = f"{s.target_file}.{s.target_field}" if s else NO_TARGET
        expected = NO_TARGET if k.TARGET_FILE == NO_TARGET else f"{k.TARGET_FILE}.{k.TARGET_FIELD}"
        rows.append({"SOURCE": f"{k.SOURCE_TABLE}.{k.SOURCE_FIELD}", "EXPECTED": expected,
                     "SUGGESTED": suggested, "CORRECT": suggested == expected})
    check = pd.DataFrame(rows, columns=["SOURCE", "EXPECTED", "SUGGESTED", "CORRECT"])
    expects_target = check["EXPECTED"] != NO_TARGET
    suggests_target = check["SUGGESTED"] != NO_TARGET
    metrics = {
        "provider": run.provider,
        "fallback_reason": run.fallback_reason,
        "suggestions": len(run.suggestions),
        "rejected_by_guardrail": len(run.rejected),
        "answer_key_fields": int(len(check)),
        "correct": int(check["CORRECT"].sum()),
        "accuracy": round(float(check["CORRECT"].mean()), 3),
        "wrong_target": int((expects_target & suggests_target & ~check["CORRECT"]).sum()),
        "missed": int((expects_target & ~suggests_target).sum()),
        "suggested_for_no_target": int((~expects_target & suggests_target).sum()),
    }
    return check, metrics


def suggest(profile_path: Path = PROFILE_CSV, report_dir: Path = REPORT_DIR,
            audit_path: Path = AUDIT_LOG, llm="env", ts: str | None = None) -> dict:
    if not Path(profile_path).exists():
        raise SystemExit(f"No field profile at {profile_path}. Run `make profile` first.")
    profile = pd.read_csv(profile_path)
    sources = build_sources(profile, load_dictionary())
    targets = load_targets()
    if llm == "env":
        llm = llm_from_env()
    run = suggest_all(sources, targets, llm=llm)

    report_dir = Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    build_queue(sources, run.suggestions).to_csv(report_dir / "review_queue.csv", index=False)
    check, metrics = evaluate(run, load_answer_key())
    check.to_csv(report_dir / "answer_key_check.csv", index=False)
    (report_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    AuditLog(audit_path).append("RUN", {
        "provider": run.provider, "prompt_sha256": run.prompt_sha256,
        "fallback_reason": run.fallback_reason, "sources": len(sources),
        "suggestions": len(run.suggestions), "rejected": run.rejected}, ts=ts)
    return metrics


def apply(decisions_path: Path = DECISIONS_CSV, queue_path: Path = QUEUE_CSV,
          approved_path: Path = APPROVED_CSV, audit_path: Path = AUDIT_LOG) -> dict:
    try:
        return apply_decisions(decisions_path, queue_path, approved_path,
                               AuditLog(audit_path), load_targets())
    except DecisionError as exc:
        raise SystemExit("Decisions not applied, nothing was written:\n- "
                         + "\n- ".join(exc.errors))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="suggest", choices=["suggest", "apply"])
    args = parser.parse_args(argv)
    if args.command == "suggest":
        m = suggest()
        print(f"Provider: {m['provider']}" + (f" (fallback: {m['fallback_reason']})" if m["fallback_reason"] else ""))
        print(f"Suggestions: {m['suggestions']}; rejected by guardrail: {m['rejected_by_guardrail']}")
        print(f"Answer key (synthetic check): {m['correct']} of {m['answer_key_fields']} correct "
              f"({m['accuracy']:.1%}); wrong target {m['wrong_target']}, missed {m['missed']}, "
              f"suggested for NO_TARGET {m['suggested_for_no_target']}")
        print(f"Review queue: {QUEUE_CSV.relative_to(PROJECT_ROOT)}")
    else:
        counts = apply()
        print(f"Approved {counts['APPROVE']}, changed {counts['CHANGE']}, rejected {counts['REJECT']}, "
              f"pending {counts['PENDING']}")
        print(f"Approved mappings: {APPROVED_CSV.relative_to(PROJECT_ROOT)}")
        ok, message = AuditLog(AUDIT_LOG).verify()
        print(f"Audit log: {message}" if ok else f"Audit log BROKEN: {message}")


if __name__ == "__main__":
    main()
