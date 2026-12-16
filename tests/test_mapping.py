"""Tests for the mapping assistant: metadata-only input, guardrails, fallback,
consultant approval and the tamper-evident audit log."""

import json

import pandas as pd
import pytest

from src.data_generation.generate_sap_data import generate, write
from src.mapping.catalog import build_sources, load_answer_key, load_dictionary, load_targets
from src.mapping.review import (DECISION_COLUMNS, NO_TARGET, AuditLog, DecisionError,
                                apply_decisions, build_queue)
from src.mapping.run_mapping import evaluate, suggest
from src.mapping.suggest import (LLMUnavailable, OllamaSuggester, build_prompt, same_object,
                                 parse_response, rule_based, suggest_all)
from src.profiling.field_profile import profile_tables
from src.profiling.loader import EXTRACTS

TS = "2026-12-15T12:00:00+00:00"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("mapping")
    tables, issues = generate(seed=42)
    write(tables, issues, raw_dir=base / "raw", truth_dir=base / "truth")
    raw = {short: pd.read_csv(base / "raw" / f"{file}.csv", dtype=str, keep_default_na=False)
           for short, file in EXTRACTS.items()}
    profile = profile_tables(raw, EXTRACTS)
    sources = build_sources(profile, load_dictionary())
    return {"base": base, "raw": raw, "profile": profile, "sources": sources,
            "targets": load_targets()}


def test_dictionary_targets_and_answer_key_agree(world):
    dictionary = load_dictionary()
    assert len(world["sources"]) == len(dictionary)
    source_keys = {(s.table, s.field) for s in world["sources"]}
    target_keys = {(t.load_file, t.field) for t in world["targets"]}
    for k in load_answer_key().itertuples():
        assert (k.SOURCE_TABLE, k.SOURCE_FIELD) in source_keys, k
        if k.TARGET_FILE != NO_TARGET:
            assert (k.TARGET_FILE, k.TARGET_FIELD) in target_keys, k


def test_prompt_carries_metadata_not_record_values(world):
    prompt = build_prompt(world["sources"], world["targets"])
    kna1, lfa1 = world["raw"]["kna1"], world["raw"]["lfa1"]
    for table, col in [(kna1, "NAME1"), (kna1, "SMTP_ADDR"), (lfa1, "NAME1"), (lfa1, "SMTP_ADDR")]:
        value = table[col].iloc[0]
        assert value and value not in prompt, f"{col} value reached the prompt"
    assert "(masked" not in prompt
    assert "Source fields:" in prompt and "Target fields:" in prompt


def test_guardrail_rejects_invented_sources_and_targets(world):
    answer = json.dumps({"mappings": [
        {"table": "BSID", "field": "KUNNR", "target_file": "08_ar_open_items",
         "target_field": "LEGACY_CUSTOMER", "confidence": 0.9, "rationale": "customer number"},
        {"table": "BSID", "field": "NOT_A_FIELD", "target_file": "08_ar_open_items",
         "target_field": "ITEM_TEXT", "confidence": 0.5, "rationale": "invented source"},
        {"table": "BSID", "field": "SGTXT", "target_file": "08_ar_open_items",
         "target_field": "MADE_UP", "confidence": 0.5, "rationale": "invented target"},
        {"table": "BSID", "field": "BUZEI", "target_file": "08_ar_open_items",
         "target_field": NO_TARGET, "confidence": 0.2, "rationale": "item key"},
    ]})
    run = parse_response(answer, world["sources"], world["targets"], "test")
    assert [(s.field, s.target_field) for s in run.suggestions] == [("KUNNR", "LEGACY_CUSTOMER")]
    assert len(run.rejected) == 2


def test_unreachable_model_falls_back_to_rule_based(world):
    def down(url, payload, timeout):
        raise LLMUnavailable("connection refused")

    run = suggest_all(world["sources"], world["targets"],
                      llm=OllamaSuggester(model="test", post=down))
    assert run.provider == "rule-based"
    assert "connection refused" in run.fallback_reason
    assert run.suggestions


def test_model_answer_is_used_when_available(world):
    def answer(url, payload, timeout):
        assert "Source fields:" in payload["prompt"]
        assert payload["options"]["temperature"] == 0
        return {"response": json.dumps({"mappings": [
            {"table": "KNA1", "field": "KUNNR", "target_file": "03_bp_customers_general",
             "target_field": "LEGACY_CUSTOMER", "confidence": 0.95, "rationale": "customer key"}]})}

    run = OllamaSuggester(model="test", post=answer).suggest(world["sources"], world["targets"])
    assert run.provider == "ollama:test"
    assert run.prompt_sha256 and run.suggestions[0].target_field == "LEGACY_CUSTOMER"


def test_rule_based_is_repeatable_and_evaluation_is_consistent(world):
    first = rule_based(world["sources"], world["targets"])
    second = rule_based(world["sources"], world["targets"])
    assert first.suggestions == second.suggestions
    check, metrics = evaluate(first, load_answer_key())
    assert len(check) == len(load_answer_key())
    assert metrics["correct"] == int(check["CORRECT"].sum())
    assert 0 <= metrics["accuracy"] <= 1


def test_suggest_writes_queue_metrics_and_audit_entry(world, tmp_path):
    profile_csv = tmp_path / "field_profile.csv"
    world["profile"].to_csv(profile_csv, index=False)
    metrics = suggest(profile_path=profile_csv, report_dir=tmp_path / "out",
                      audit_path=tmp_path / "audit.jsonl", llm=None, ts=TS)
    queue = pd.read_csv(tmp_path / "out" / "review_queue.csv", dtype=str, keep_default_na=False)
    assert len(queue) == len(world["sources"])
    assert metrics["provider"] == "rule-based"
    assert AuditLog(tmp_path / "audit.jsonl").verify()[0]


def _queue(world):
    return build_queue(world["sources"], rule_based(world["sources"], world["targets"]).suggestions)


def _write_decisions(path, rows):
    pd.DataFrame(rows, columns=DECISION_COLUMNS).to_csv(path, index=False)


def _blank(queue_row, **extra):
    row = {c: "" for c in DECISION_COLUMNS}
    row.update(SOURCE_TABLE=queue_row.SOURCE_TABLE, SOURCE_FIELD=queue_row.SOURCE_FIELD, **extra)
    return row


def test_pending_suggestions_are_never_approved(world, tmp_path):
    queue = _queue(world)
    queue_path, decisions_path = tmp_path / "queue.csv", tmp_path / "decisions.csv"
    queue.to_csv(queue_path, index=False)
    rows = [_blank(r) for r in queue.head(3).itertuples()]
    _write_decisions(decisions_path, rows)
    approved = tmp_path / "approved.csv"
    counts = apply_decisions(decisions_path, queue_path, approved,
                             AuditLog(tmp_path / "audit.jsonl"), world["targets"], ts=TS)
    assert counts["PENDING"] == 3
    assert len(pd.read_csv(approved)) == 0


def test_approval_needs_a_named_reviewer(world, tmp_path):
    queue = _queue(world)
    suggested = queue[queue["SUGGESTED_FIELD"] != NO_TARGET].iloc[0]
    queue_path, decisions_path = tmp_path / "queue.csv", tmp_path / "decisions.csv"
    queue.to_csv(queue_path, index=False)
    _write_decisions(decisions_path, [_blank(suggested, DECISION="APPROVE")])
    with pytest.raises(DecisionError, match="REVIEWER"):
        apply_decisions(decisions_path, queue_path, tmp_path / "approved.csv",
                        AuditLog(tmp_path / "audit.jsonl"), world["targets"], ts=TS)
    assert not (tmp_path / "approved.csv").exists()


def test_change_needs_a_real_target(world, tmp_path):
    queue = _queue(world)
    queue_path, decisions_path = tmp_path / "queue.csv", tmp_path / "decisions.csv"
    queue.to_csv(queue_path, index=False)
    _write_decisions(decisions_path, [_blank(queue.iloc[0], DECISION="CHANGE", REVIEWER="A",
                                             TARGET_FILE="08_ar_open_items", TARGET_FIELD="MADE_UP")])
    with pytest.raises(DecisionError, match="unknown target"):
        apply_decisions(decisions_path, queue_path, tmp_path / "approved.csv",
                        AuditLog(tmp_path / "audit.jsonl"), world["targets"], ts=TS)


def test_approve_change_and_reject_are_applied_and_logged(world, tmp_path):
    queue = _queue(world)
    suggested = queue[queue["SUGGESTED_FIELD"] != NO_TARGET].iloc[0]
    other = queue[queue["SOURCE_FIELD"] == "SGTXT"].iloc[0] if (queue["SOURCE_FIELD"] == "SGTXT").any() else queue.iloc[1]
    third = queue.iloc[2]
    queue_path, decisions_path = tmp_path / "queue.csv", tmp_path / "decisions.csv"
    queue.to_csv(queue_path, index=False)
    _write_decisions(decisions_path, [
        _blank(suggested, DECISION="APPROVE", REVIEWER="Consultant A", COMMENT="fine"),
        _blank(other, DECISION="CHANGE", REVIEWER="Consultant A", TARGET_FILE="08_ar_open_items",
               TARGET_FIELD="ITEM_TEXT"),
        _blank(third, DECISION="REJECT", REVIEWER="Consultant B"),
    ])
    audit = AuditLog(tmp_path / "audit.jsonl")
    approved = tmp_path / "approved.csv"
    counts = apply_decisions(decisions_path, queue_path, approved, audit, world["targets"], ts=TS)
    assert (counts["APPROVE"], counts["CHANGE"], counts["REJECT"]) == (1, 1, 1)
    out = pd.read_csv(approved, dtype=str, keep_default_na=False)
    assert len(out) == 2
    assert set(out["APPROVED_BY"]) == {"Consultant A"}
    ok, message = audit.verify()
    assert ok, message
    events = [json.loads(line)["event"] for line in audit.path.read_text().splitlines()]
    assert events.count("DECISION") == 3 and events[-1] == "APPLY"


def test_audit_log_detects_an_edited_entry(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append("RUN", {"n": 1}, ts=TS)
    log.append("DECISION", {"decision": "APPROVE"}, ts=TS)
    assert log.verify()[0]
    lines = log.path.read_text().splitlines()
    entry = json.loads(lines[0])
    entry["data"]["n"] = 2
    lines[0] = json.dumps(entry, sort_keys=True)
    log.path.write_text("\n".join(lines) + "\n")
    ok, message = log.verify()
    assert not ok and "entry 1" in message


def test_a_field_never_maps_to_another_business_object(world, tmp_path):
    answer = json.dumps({"mappings": [
        {"table": "LFA1", "field": "NAME1", "target_file": "03_bp_customers_general",
         "target_field": "NAME", "confidence": 0.9, "rationale": "name"}]})
    run = parse_response(answer, world["sources"], world["targets"], "test")
    assert not run.suggestions and "object mismatch" in run.rejected[0]
    for s in rule_based(world["sources"], world["targets"]).suggestions:
        assert same_object(s.table, s.target_file), s

    queue = _queue(world)
    queue_path, decisions_path = tmp_path / "queue.csv", tmp_path / "decisions.csv"
    queue.to_csv(queue_path, index=False)
    _write_decisions(decisions_path, [_blank(queue[(queue.SOURCE_TABLE == "LFA1") & (queue.SOURCE_FIELD == "NAME1")].iloc[0],
                                             DECISION="CHANGE", REVIEWER="A",
                                             TARGET_FILE="03_bp_customers_general", TARGET_FIELD="NAME")])
    with pytest.raises(DecisionError, match="different business object"):
        apply_decisions(decisions_path, queue_path, tmp_path / "approved.csv",
                        AuditLog(tmp_path / "audit.jsonl"), world["targets"], ts=TS)
