"""Consultant review: suggestions become a queue, decisions go to an append-only audit log,
and only approved mappings are written out. Pending rows are never approved.

Decision file (config/mapping/decisions.csv), one row per source field the consultant decides:
    DECISION  APPROVE (take the suggestion), CHANGE (use TARGET_FILE/TARGET_FIELD),
              REJECT, or blank = still pending
    REVIEWER  required for every decision
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.mapping.catalog import TargetField
from src.mapping.suggest import NO_TARGET, Suggestion, SourceField, same_object

VALID_DECISIONS = {"APPROVE", "REJECT", "CHANGE"}
GENESIS = "0" * 64
QUEUE_COLUMNS = ["SOURCE_TABLE", "SOURCE_FIELD", "SOURCE_DESCRIPTION", "SUGGESTED_FILE",
                 "SUGGESTED_FIELD", "CONFIDENCE", "PROVIDER", "RATIONALE"]
DECISION_COLUMNS = ["SOURCE_TABLE", "SOURCE_FIELD", "DECISION", "TARGET_FILE", "TARGET_FIELD",
                    "REVIEWER", "COMMENT"]
APPROVED_COLUMNS = ["SOURCE_TABLE", "SOURCE_FIELD", "TARGET_FILE", "TARGET_FIELD",
                    "APPROVED_BY", "APPROVED_AT"]


class DecisionError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _digest(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class AuditLog:
    """Append-only log. Each line carries the hash of the line before it, so any edit,
    insertion or deletion breaks the chain and verify() reports it."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _lines(self) -> list[str]:
        return self.path.read_text().splitlines() if self.path.exists() else []

    def append(self, event: str, data: dict, ts: str | None = None) -> dict:
        lines = self._lines()
        prev = json.loads(lines[-1])["hash"] if lines else GENESIS
        entry = {"seq": len(lines) + 1, "ts": ts or now_iso(), "event": event,
                 "data": data, "prev_hash": prev}
        entry["hash"] = _digest(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def verify(self) -> tuple[bool, str]:
        prev, count = GENESIS, 0
        for count, line in enumerate(self._lines(), start=1):
            entry = json.loads(line)
            body = {k: v for k, v in entry.items() if k != "hash"}
            if entry.get("seq") != count:
                return False, f"entry {count}: sequence number is wrong"
            if entry["prev_hash"] != prev:
                return False, f"entry {count}: previous hash does not match"
            if _digest(body) != entry["hash"]:
                return False, f"entry {count}: content was changed"
            prev = entry["hash"]
        return True, f"{count} entries verified"


def build_queue(sources: list[SourceField], suggestions: list[Suggestion]) -> pd.DataFrame:
    """One row per source field in scope, so the consultant sees fields with no suggestion too."""
    by_key = {(s.table, s.field): s for s in suggestions}
    rows = []
    for s in sources:
        sug = by_key.get((s.table, s.field))
        rows.append({
            "SOURCE_TABLE": s.table, "SOURCE_FIELD": s.field, "SOURCE_DESCRIPTION": s.description,
            "SUGGESTED_FILE": sug.target_file if sug else "",
            "SUGGESTED_FIELD": sug.target_field if sug else NO_TARGET,
            "CONFIDENCE": sug.confidence if sug else "",
            "PROVIDER": sug.provider if sug else "",
            "RATIONALE": sug.rationale if sug else "no target above the threshold",
        })
    return pd.DataFrame(rows, columns=QUEUE_COLUMNS)


def read_table(path: Path, columns: list[str]) -> pd.DataFrame:
    if not Path(path).exists():
        return pd.DataFrame(columns=columns)
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def validate_decisions(decisions: pd.DataFrame, queue: pd.DataFrame,
                       targets: list[TargetField]) -> list[str]:
    errors = []
    queue_rows = {(r.SOURCE_TABLE, r.SOURCE_FIELD): r for r in queue.itertuples()}
    target_keys = {(t.load_file, t.field) for t in targets}
    seen = set()
    for line, r in enumerate(decisions.itertuples(), start=2):   # line 1 is the header
        decision = r.DECISION.strip().upper()
        if not decision:
            continue                                              # pending: nothing to check
        where = f"line {line} ({r.SOURCE_TABLE}.{r.SOURCE_FIELD})"
        key = (r.SOURCE_TABLE, r.SOURCE_FIELD)
        if key not in queue_rows:
            errors.append(f"{where}: field is not in the review queue")
            continue
        if key in seen:
            errors.append(f"{where}: field is decided twice")
        seen.add(key)
        if decision not in VALID_DECISIONS:
            errors.append(f"{where}: DECISION must be APPROVE, CHANGE, REJECT or blank")
            continue
        if not r.REVIEWER.strip():
            errors.append(f"{where}: a named REVIEWER is required")
        q = queue_rows[key]
        if decision == "APPROVE" and q.SUGGESTED_FIELD == NO_TARGET:
            errors.append(f"{where}: nothing was suggested; use CHANGE with a target")
        if decision == "CHANGE" and (r.TARGET_FILE, r.TARGET_FIELD) not in target_keys:
            errors.append(f"{where}: unknown target {r.TARGET_FILE}.{r.TARGET_FIELD}")
        if decision in ("APPROVE", "CHANGE"):
            file = q.SUGGESTED_FILE if decision == "APPROVE" else r.TARGET_FILE
            if file and not same_object(r.SOURCE_TABLE, file):
                errors.append(f"{where}: {r.SOURCE_TABLE} is not a {file} field (different business object)")
    return errors


def apply_decisions(decisions_path: Path, queue_path: Path, approved_path: Path,
                    audit: AuditLog, targets: list[TargetField], ts: str | None = None) -> dict:
    """Validate every decision first; write nothing if any row is wrong."""
    ts = ts or now_iso()
    decisions = read_table(decisions_path, DECISION_COLUMNS)
    queue = pd.read_csv(queue_path, dtype=str, keep_default_na=False)
    errors = validate_decisions(decisions, queue, targets)
    if errors:
        raise DecisionError(errors)

    queue_rows = {(r.SOURCE_TABLE, r.SOURCE_FIELD): r for r in queue.itertuples()}
    counts = {"APPROVE": 0, "CHANGE": 0, "REJECT": 0, "PENDING": 0}
    approved = []
    for r in decisions.itertuples():
        decision = r.DECISION.strip().upper()
        if not decision:
            counts["PENDING"] += 1
            continue
        q = queue_rows[(r.SOURCE_TABLE, r.SOURCE_FIELD)]
        if decision == "APPROVE":
            target_file, target_field = q.SUGGESTED_FILE, q.SUGGESTED_FIELD
        elif decision == "CHANGE":
            target_file, target_field = r.TARGET_FILE, r.TARGET_FIELD
        else:
            target_file, target_field = "", ""
        counts[decision] += 1
        reviewer = r.REVIEWER.strip()
        audit.append("DECISION", {
            "source": f"{r.SOURCE_TABLE}.{r.SOURCE_FIELD}", "decision": decision,
            "target": f"{target_file}.{target_field}" if target_file else "",
            "reviewer": reviewer, "comment": r.COMMENT.strip()}, ts=ts)
        if decision in ("APPROVE", "CHANGE"):
            approved.append({"SOURCE_TABLE": r.SOURCE_TABLE, "SOURCE_FIELD": r.SOURCE_FIELD,
                             "TARGET_FILE": target_file, "TARGET_FIELD": target_field,
                             "APPROVED_BY": reviewer, "APPROVED_AT": ts})

    approved_df = pd.DataFrame(approved, columns=APPROVED_COLUMNS)
    Path(approved_path).parent.mkdir(parents=True, exist_ok=True)
    approved_df.to_csv(approved_path, index=False)
    digest = hashlib.sha256(Path(approved_path).read_bytes()).hexdigest()
    audit.append("APPLY", {**counts, "approved_file_sha256": digest}, ts=ts)
    return counts
