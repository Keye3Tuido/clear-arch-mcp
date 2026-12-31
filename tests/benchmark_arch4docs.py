"""Measure the same scoped check used by MCP, with a deterministic offline collection."""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

from cleararch.adapters import reports
from cleararch.core import service
from cleararch.infra import plugins


def _fixture(root, size):
    (root / "domain").mkdir()
    (root / "web").mkdir()
    policy = root / "domain/policy.md"
    asset = root / "web/plot.png"
    policy.write_bytes("# Policy\n\n额度默认值为 5 次。\n".encode())
    asset.write_bytes(b"\x89PNG\r\n\x1a\n")
    for i in range(1, size):
        doc = root / f"web/guide-{i}.md"
        text = (f"# API {i}\n\n## 请求限制\n\n端点 {i} 共享账户的 `额度`。\n\n"
                f"依据：[限制 {i}](../domain/policy.md#policy)\n")
        if i == 1:
            text += "\n![图表](plot.png)\n"
        doc.write_bytes(text.encode())
    return policy, doc, asset


def _extend_guides(root, size, sections):
    """Vary chapter count independently of the number of consuming documents."""
    for n in range(1, size):
        with (root / f"web/guide-{n}.md").open("ab") as stream:
            for j in range(1, sections + 1):
                text = (f"\n## 选项 {j}\n\n接口 {n} 的第 {j} 个筛选项适用于团队套餐。"
                        f"每个账户每周可以更改 {j + 1} 次筛选条件，临时项目沿用父组的区域设置。\n\n"
                        f"页面 {n} 的示例 {j} 只展示当前季度的汇总数据。"
                        f"查看明细请使用报表 {n}-{j}，历史记录保留在原始账户中。\n")
                if j in (3, 11, 15, 22):
                    text += "\n[计费条款](../domain/policy.md#policy)\n"
                stream.write(text.encode())


def measure(root: Path, size: int, budget: int, *, sections: int = 0):
    policy, local, asset = _fixture(root, size)
    if sections:
        _extend_guides(root, size, sections)
    corpus = sum(p.stat().st_size for p in root.rglob("*.md"))
    service.prepare(root)
    cache = plugins._FragmentCache()
    parse_count = 0
    run = plugins._run

    def capture(*args):
        nonlocal parse_count
        response = run(*args)
        parse_count += len(response.get("arch4docs_cache_updates", {}))
        return response

    rows = []
    resident = True

    def check(label, target, expected, *, affected=0, broken=0):
        nonlocal parse_count, resident
        parse_count = 0
        path = target.relative_to(root).as_posix()
        started = perf_counter()
        response, _ = reports.check(root, scope="files", files=[path], include=["deps", "cycles", "metrics"],
                                    compact=True, refresh_adr=False)
        elapsed = (perf_counter() - started) * 1000
        docs = response["architecture"]["documents"]
        impact = docs["impact"]["dependencies"]
        warnings = [w for w in response["warnings"] if w["rule"] == "DOC-LINK"]
        rules = response["standard"]["assessment"]["overview"]["rules"]
        if rules != 52 or docs["totals"]["file"] != size or response["blocking"]:
            raise RuntimeError(f"{label}: incomplete check or unexpected blockers")
        if resident and parse_count != expected:
            raise RuntimeError(f"{label}: expected {expected} parses, got {parse_count}")
        if impact != affected or len(warnings) != broken:
            raise RuntimeError(f"{label}: unexpected impact {impact} or broken links {warnings}")
        if cache._size > budget or len(cache._entries) > plugins.FRAGMENT_CACHE_MAX_FILES:
            raise RuntimeError("cache exceeded its bounds")
        resident = len(cache._entries) == size
        rows.append({"scenario": label, "ms": round(elapsed, 2), "parsed": parse_count,
                     "affected": impact, "broken": len(warnings), "cached_files": len(cache._entries),
                     "cache_bytes": cache._size, "review_pairs": docs["selected"].get("candidate", 0)})
        return docs, response["blocking"], warnings

    with patch.object(plugins, "_FRAGMENTS", cache), patch.object(plugins, "FRAGMENT_CACHE_MAX_BYTES", budget), \
            patch.object(plugins, "_run", capture):
        cold = check("cold", local, size)
        if check("warm", local, 0) != cold:
            raise RuntimeError("a warm check differs from a cold one")
        local.write_bytes(local.read_bytes() + b"\nLocal note.\n")
        check("one_edit", local, 1)
        policy.write_bytes(policy.read_bytes().replace(b"5", b"7"))
        check("shared_definition", policy, 1, affected=size - 1)
        moved = asset.with_name("moved.png")
        asset.rename(moved)
        check("move_asset", asset, 0, broken=1)
        moved.rename(asset)
        check("restore_asset", asset, 0)
        asset.unlink()
        check("delete_asset", asset, 0, broken=1)
        asset.write_bytes(b"\x89PNG\r\n\x1a\n")
        reference = check("restored", local, 0)
        cache = plugins._FragmentCache()
        with patch.object(plugins, "_FRAGMENTS", cache):
            resident = True
            if check("rebuild", local, size) != reference:
                raise RuntimeError("rebuilding the cache changed the findings")
    records = sum(p.stat().st_size for p in (root / ".cleararch").rglob("*") if p.is_file())
    return {"documents": size, "source_bytes": corpus, "records_bytes": records + (root / "arch.yml").stat().st_size,
            "scenarios": rows}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sizes", nargs="+", type=int, default=[100, 1000])
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--sections", type=int, default=0, help="additional sections per guide")
    p.add_argument("--cache-kib", type=int, default=plugins.FRAGMENT_CACHE_MAX_BYTES // 1024)
    args = p.parse_args()
    if min(args.sizes) < 2 or args.rounds < 1 or args.cache_kib < 0 or args.sections < 0:
        p.error("use at least two documents, one round and non-negative cache and section counts")
    results = []
    for size in args.sizes:
        samples = []
        for _ in range(args.rounds):
            with tempfile.TemporaryDirectory() as tmp:
                samples.append(measure(Path(tmp).resolve(), size, args.cache_kib * 1024, sections=args.sections))
        result = samples[0]
        for i, scenario in enumerate(result["scenarios"]):
            times = [s["scenarios"][i]["ms"] for s in samples]
            scenario.update(ms=round(median(times), 2), max_ms=max(times))
        results.append(result)
    print(json.dumps({"rounds": args.rounds, "cache_kib": args.cache_kib, "sections": args.sections,
                      "results": results}, indent=2))


if __name__ == "__main__":
    main()
