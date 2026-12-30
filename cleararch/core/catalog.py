"""Read the packaged rule catalog and examples independently of project checks."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable

from . import ServiceError, ports

_QUESTIONS = {
    "CMP-01": "Did this change put logic used by different groups of people into one module?",
    "CLS-01": "Did it modify existing logic in inner layers where an extension would do?",
    "CMP-06": "Did it merge similar code? Do both places always change together?",
    "DEP-07": "Is every value crossing a layer boundary a simple data structure?",
    "TST-02": "Can the new business logic be tested without UI, database, engine or hardware?",
}
SELF_REVIEW = list(_QUESTIONS)
SELF_REVIEW_QUESTIONS = [f"{rid}: {question}" for rid, question in _QUESTIONS.items()]


def rule_ids() -> set[str]:
    """The documented rule IDs used to validate decisions and waiver requests."""
    return {row["id"] for row in _rule_rows(rules_document())}


def rules_document() -> str:
    path = _DATA / "architecture-rules.md"
    if not path.is_file():
        raise ServiceError("rules document not found; reinstall cleararch")
    return ports.storage().text(path)


def rule(rule_id: str) -> dict:
    """Look up one rule (``DEP-07``) or a group (``DEP``) in the rules document."""
    rule_id = rule_id.strip().upper()
    rows = _rule_rows(rules_document())
    if "-" in rule_id:
        hits = [r for r in rows if r["id"] == rule_id]
    else:
        hits = [r for r in rows if r["id"].split("-")[0] == rule_id]
    examples = _rule_examples()
    hits = [{**r, **({"example": examples[r["id"]]["bad"], "how_to_fix": examples[r["id"]]["fix"]}
                     if r["id"] in examples else {})} for r in hits]
    if not hits:
        raise ServiceError(f"no rule {rule_id}; known groups: "
                           + ", ".join(sorted({r['id'].split('-')[0] for r in rows})))
    return {"query": rule_id, "rules": hits}


def _rule_examples() -> dict:
    p = _DATA / "rule-examples.json"
    return json.loads(ports.storage().text(p)) if p.is_file() else {}


def self_review(rule_ids: Iterable[str] = SELF_REVIEW) -> dict:
    found = []
    for rid in rule_ids:
        try:
            found.extend(rule(rid)["rules"])
        except ServiceError:
            continue
    return {"questions": SELF_REVIEW_QUESTIONS, "rules": found}


def _rule_rows(doc: str) -> list[dict]:
    """Rows of every markdown table whose first column is a rule id, keyed by header names."""
    rows, header = [], None
    for line in doc.splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if header is None:
            header = cells
            continue
        if _RULE_ID.match(cells[0]):
            row = {"id": cells[0]}
            for name, value in zip(header[1:], cells[1:]):
                row[_RULE_FIELDS.get(name, name)] = value
            rows.append(row)
    return rows


_RULE_ID = re.compile(r"[A-Z]{3}-[0-9]{2}$")
_RULE_FIELDS = {"规则": "rule", "出处": "source", "检查": "check"}
_DATA = Path(__file__).resolve().parent.parent / "data"
