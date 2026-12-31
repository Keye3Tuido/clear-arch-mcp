"""Measure isolated review rounds, MCP use-case calls and journal size for independent services."""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

from cleararch.core import service


def _read(root, *, include_units=False):
    """Read only the pages required for pending pairs or the initial assignments."""
    offset, calls = 0, 0
    units, comparisons = {}, []
    while True:
        data = service.context(root, doc_offset=offset)["architecture"]["documents"]
        calls += 1
        for u in data["units"]:
            units[u["file"], u["line"]] = {k: u[k] for k in ("file", "line", "hash")}
        comparisons.extend(c for c in data.get("candidates", ()) if c["role"] == "compare")
        selected = data["selected"]
        count = max(selected.get("candidate", 0), selected.get("unit", 0) if include_units else 0)
        offset = data.get("next_offset")
        if not offset or offset >= count:
            return units, comparisons, calls


def _decision(relations):
    return {"rule": "CMP-06", "decision": "超时参数分别由各服务的契约确定。",
            "reason": "每份契约都明文授权该服务独立设置超时，各服务之间没有统一的默认值。",
            "doc_relations": relations}


def _measure(root, size, kind):
    source = {}
    for i in range(size):
        name = f"service-{i:03}.md"
        source[name] = (f"# 服务 {i}\n\n服务 {i} 独立设置连接超时。\n\n"
                        f"## 参数\n\n超时默认值为 {i+1} 秒。\n").encode()
        (root / name).write_bytes(source[name])
    service.prepare(root)
    rounds, calls, units = [], 0, {}
    start = perf_counter()
    while True:
        # Both strategies read the same complete contract index once. Later
        # candidate pages may carry only a subset of the associated endpoints.
        found, comparisons, pages = _read(root, include_units=not rounds)
        units.update(found)
        calls += pages
        if not comparisons:
            break
        if len(rounds) >= size:
            raise AssertionError("review did not converge")
        if kind == "scope":
            rows = [{"kind": kind, "subject": "超时 (default)", "partition": "独立服务",
                     "source": units[name, 7], "target": units[name, 1]} for name in source]
        else:
            rows = [{"kind": kind, "subject": c["subject"], "source": units[c["file"], c["line"]],
                     "target": units[c["target"], c["target_line"]]} for c in comparisons]
        item = _decision(rows)
        if not service.record_decisions(root, [item])["written"]:
            raise AssertionError("a new conclusion was expected")
        rounds.append(len(rows))
        calls += 1
    ms = 1000 * (perf_counter() - start)
    expected = size if kind == "scope" else size * (size - 1) // 2
    if sum(rounds) != expected or service.record_decisions(root, [item])["written"]:
        raise AssertionError("unexpected coverage or retry was not idempotent")
    if any((root / name).read_bytes() != content for name, content in source.items()):
        raise AssertionError("review changed the original documents")
    journal = sum(p.stat().st_size for p in (root / ".cleararch").rglob("*.jsonl"))
    # An unassigned claim must remain comparable to every existing service.
    extra = "supplement.md"
    (root / extra).write_bytes("# 补充说明\n\n超时默认值为 120 秒。\n".encode())
    units, pending, _ = _read(root, include_units=True)
    if len(pending) != size:
        raise AssertionError("the new claim was hidden by a previous decision")
    if kind == "scope":
        member = {"kind": "scope", "subject": "超时 (default)", "partition": "独立服务",
                  "source": units[extra, 3], "target": units["service-000.md", 1]}
        service.record_decisions(root, [_decision([member])])
        _, matches, _ = _read(root)
        if len(matches) != 1 or {matches[0]["file"], matches[0]["target"]} != {extra, "service-000.md"}:
            raise AssertionError("the differing value in the same service must remain visible")
    return {"services": size, "kind": kind, "judgements": sum(rounds), "rounds": len(rounds),
            "context_and_record_calls": calls, "journal_bytes": journal, "ms": round(ms, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--services", type=int, nargs="+", default=[4, 8, 12])
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if min(args.services) < 2 or max(args.services) > 64 or args.repeat < 1:
        parser.error("use 2–64 services and at least one repetition")
    for size in args.services:
        samples = {"independent": [], "scope": []}
        for n in range(args.repeat):
            for kind in (reversed(samples) if n % 2 else samples):
                with tempfile.TemporaryDirectory() as temp:
                    samples[kind].append(_measure(Path(temp).resolve(), size, kind))
        for results in samples.values():
            row = dict(results[0])
            row["median_ms"] = round(median(r["ms"] for r in results), 2)
            del row["ms"]
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
