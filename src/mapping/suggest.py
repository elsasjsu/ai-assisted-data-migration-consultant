"""Propose mappings from legacy SAP fields to load-file fields.

Two suggesters share one guardrail:
    rule-based  deterministic baseline: overlap of the SAP short text with the target
                description, same type family only. Always available. The default.
    ollama      a model running on this machine (Ollama). It receives metadata only.

Whatever the suggester returns is checked against the known source and target
fields. Invented fields are rejected, and a failed model call falls back to the
rule-based suggester with the reason recorded.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from dataclasses import field as dc_field

from src.mapping.catalog import SourceField, TargetField

NO_TARGET = "NO_TARGET"
RULE_THRESHOLD = 0.15

# Business object of each source table and load file. A field may only map to a file of
# the same object: a vendor field never goes into a customer load file, a company code
# never into a cost-center file. This is a hard rule, not a suggestion.
SOURCE_OBJECT = {"KNA1": "customer", "KNB1": "customer", "BSID": "customer",
                 "LFA1": "vendor", "LFB1": "vendor", "BSIK": "vendor",
                 "SKB1": "gl_account", "CSKS": "cost_center", "PROJ": "project", "PRPS": "project",
                 "COBRB": "settlement"}
TARGET_OBJECT = {"01_cost_centers": "cost_center", "02_gl_accounts": "gl_account",
                 "03_bp_customers_general": "customer", "03_bp_customers_company_code": "customer",
                 "04_bp_vendors_general": "vendor", "04_bp_vendors_company_code": "vendor",
                 "05_projects": "project", "06_wbs_elements": "project",
                 "07_settlement_rules": "settlement", "08_ar_open_items": "customer",
                 "09_ap_open_items": "vendor"}
STOPWORDS = {"a", "an", "and", "at", "by", "for", "from", "in", "is", "key", "of",
             "on", "the", "to", "with"}


class LLMUnavailable(Exception):
    """The local model could not be reached or did not answer."""


@dataclass(frozen=True)
class Suggestion:
    table: str
    field: str
    target_file: str
    target_field: str
    confidence: float
    provider: str
    rationale: str


@dataclass
class Run:
    provider: str
    suggestions: list[Suggestion]
    rejected: list[str] = dc_field(default_factory=list)  # guardrail rejections, with reason
    prompt_sha256: str = ""                               # hash of the exact prompt sent to a model
    fallback_reason: str = ""                             # why the rule-based path ran instead


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS}


def _compatible(source: SourceField, target: TargetField) -> bool:
    return source.kind == target.kind or "text" in (source.kind, target.kind)


def same_object(source_table: str, target_file: str) -> bool:
    """True only when both sides are known and belong to the same business object."""
    obj = SOURCE_OBJECT.get(source_table)
    return obj is not None and obj == TARGET_OBJECT.get(target_file)


def rule_based(sources: list[SourceField], targets: list[TargetField]) -> Run:
    suggestions = []
    for s in sources:
        s_tokens = _tokens(s.description)
        best, best_score, best_shared = None, 0.0, set()
        for t in targets:
            if not _compatible(s, t) or not same_object(s.table, t.load_file):
                continue
            t_tokens = _tokens(t.description)
            shared = s_tokens & t_tokens
            if not shared:
                continue
            score = len(shared) / len(s_tokens | t_tokens)
            if score > best_score:
                best, best_score, best_shared = t, score, shared
        if best is not None and best_score >= RULE_THRESHOLD:
            suggestions.append(Suggestion(
                s.table, s.field, best.load_file, best.field, round(best_score, 2),
                "rule-based", "Shared terms with target: " + ", ".join(sorted(best_shared))))
    return Run("rule-based", suggestions)


def build_prompt(sources: list[SourceField], targets: list[TargetField]) -> str:
    src = [f"- {s.key} | {s.description} | type {s.kind} | filled {s.fill_rate:.0%} | "
           f"distinct {s.distinct} | length {s.min_len}-{s.max_len} | "
           f"shapes {s.shapes or 'not shown'}" for s in sources]
    tgt = [f"- {t.key} | type {t.kind} | {t.description}" for t in targets]
    return (
        "You propose mappings from legacy SAP fields (ECC) to S/4HANA load-file fields "
        "for a data migration. You see field names, SAP short texts, types and value "
        "shapes only. You never see record values and must not guess them.\n"
        "Rules:\n"
        "- Map a source field only to a target field with the same meaning.\n"
        "- If no target fits, answer target_field \"NO_TARGET\".\n"
        "- Use only the field keys listed below.\n"
        "Answer with a JSON object: {\"mappings\": [{\"table\": ..., \"field\": ..., "
        "\"target_file\": ..., \"target_field\": ..., \"confidence\": 0 to 1, "
        "\"rationale\": \"at most 15 words\"}]}\n\n"
        "Source fields:\n" + "\n".join(src) + "\n\nTarget fields:\n" + "\n".join(tgt) + "\n"
    )


def parse_response(text: str, sources: list[SourceField], targets: list[TargetField],
                   provider: str) -> Run:
    """Keep only suggestions that name a known source field and a known target field."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"model answer is not JSON: {exc}") from exc
    items = data.get("mappings", []) if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("model answer has no mappings list")

    source_keys = {(s.table, s.field) for s in sources}
    target_keys = {(t.load_file, t.field) for t in targets}
    seen, suggestions, rejected = set(), [], []
    for item in items:
        try:
            key = (str(item["table"]), str(item["field"]))
            tkey = (str(item["target_file"]), str(item["target_field"]))
        except (KeyError, TypeError):
            rejected.append(f"malformed item: {str(item)[:120]}")
            continue
        if key not in source_keys:
            rejected.append(f"unknown source {key[0]}.{key[1]}")
            continue
        if key in seen:
            rejected.append(f"duplicate source {key[0]}.{key[1]}")
            continue
        seen.add(key)
        if tkey[1] == NO_TARGET:
            continue
        if tkey not in target_keys:
            rejected.append(f"unknown target {tkey[0]}.{tkey[1]} for {key[0]}.{key[1]}")
            continue
        if not same_object(key[0], tkey[0]):
            rejected.append(f"object mismatch: {key[0]}.{key[1]} is not a {tkey[0]} field")
            continue
        try:
            confidence = min(max(float(item.get("confidence", 0)), 0.0), 1.0)
        except (TypeError, ValueError):
            confidence = 0.0
        suggestions.append(Suggestion(key[0], key[1], tkey[0], tkey[1], round(confidence, 2),
                                      provider, str(item.get("rationale", ""))[:200]))
    return Run(provider, suggestions, rejected)


def _http_post(url: str, payload: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except OSError as exc:  # includes URLError and timeouts
        raise LLMUnavailable(str(exc)) from exc


class OllamaSuggester:
    """Sends metadata to a model served by Ollama. Defaults to this machine (localhost)."""

    def __init__(self, model: str | None = None, url: str | None = None,
                 timeout: float = 120, post=_http_post):
        self.model = model or os.environ.get("MAPPING_MODEL", "llama3.1:8b")
        self.url = (url or os.environ.get("OLLAMA_URL", "http://localhost:11434")).rstrip("/")
        self.timeout = timeout
        self._post = post

    @property
    def provider(self) -> str:
        return f"ollama:{self.model}"

    def suggest(self, sources: list[SourceField], targets: list[TargetField]) -> Run:
        prompt = build_prompt(sources, targets)
        payload = {"model": self.model, "prompt": prompt, "stream": False,
                   "format": "json", "options": {"temperature": 0}}
        answer = self._post(f"{self.url}/api/generate", payload, self.timeout)
        if not isinstance(answer, dict):
            raise ValueError("model reply is not an object")
        run = parse_response(str(answer.get("response", "")), sources, targets, self.provider)
        run.prompt_sha256 = hashlib.sha256(prompt.encode()).hexdigest()
        return run


def llm_from_env() -> OllamaSuggester | None:
    """MAPPING_PROVIDER=ollama switches the model on; anything else keeps the rule-based path."""
    return OllamaSuggester() if os.environ.get("MAPPING_PROVIDER", "rule-based") == "ollama" else None


def suggest_all(sources: list[SourceField], targets: list[TargetField], llm=None) -> Run:
    if llm is None:
        return rule_based(sources, targets)
    try:
        return llm.suggest(sources, targets)
    except (LLMUnavailable, ValueError) as exc:
        run = rule_based(sources, targets)
        run.fallback_reason = f"{llm.provider} failed: {exc}"
        return run
