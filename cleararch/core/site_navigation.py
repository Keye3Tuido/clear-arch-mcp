"""Expose positions in explicit site navigation without publishing configuration text."""
from pathlib import Path
import re

from . import ports, yamlsubset


def _entries(items, positions, group):
    for item in items:
        line = next(positions, None)
        if line is None:
            raise ValueError("missing navigation position")
        if isinstance(item, dict) and len(item) == 1:
            item = next(iter(item.values()))
        if isinstance(item, list):
            yield from _entries(item, positions, line)
        elif isinstance(item, str):
            yield item, line, group
        else:
            raise ValueError("unsupported navigation item")


def _parse(raw):
    text = raw.decode("utf-8-sig")
    lines = text.splitlines()
    if len(lines) > 512:
        raise ValueError("navigation budget")
    data = yamlsubset.loads(text)
    if (not isinstance(data, dict) or not isinstance(data.get("nav"), list)
            or any(key in data for key in ("INHERIT", "not_in_nav", "exclude_docs", "draft_docs"))):
        return None
    folder = data.get("docs_dir", "docs")
    if not isinstance(folder, str) or not re.fullmatch(r"[\w-]+(?:/[\w-]+)*/?", folder):
        return None
    start = next((n for n, row in enumerate(lines, 1) if re.fullmatch(r"nav:\s*(?:#.*)?", row)), None)
    if not start:
        return None
    rows = []
    for n, row in enumerate(lines[start:], start + 1):
        if not row.strip() or row.lstrip().startswith("#"):
            continue
        if row.lstrip().startswith("- "):
            rows.append(n)
        elif row == row.lstrip():
            break
        else:
            return None
    positions = iter(rows)
    entries = list(_entries(data["nav"], positions, start))
    if not entries or next(positions, None) is not None:
        return None
    return folder.rstrip("/") + "/", start, rows[-1], entries


def inspect(root, pages, dirty, base, limits):
    """Only use known public document paths. Never follow a path from YAML."""
    raw = ports.storage().source(root, Path("mkdocs.yml"), 32768)
    if not raw:
        return None, {}, []
    try:
        parsed = _parse(raw)
    except (ValueError, RecursionError):
        limits.add("site_navigation_unverified")
        return None, {}, []
    if not parsed:
        return None, {}, []
    folder, first, last, entries = parsed
    pages = set(pages)
    listed, siblings = {}, {}
    for value, line, group in entries:
        if value.startswith(("*", "&", "!")) or "/../" in value or "/./" in value:
            return None, {}, []
        path = folder + value.removeprefix("./")
        if path not in pages:
            continue
        listed[path] = (line, group) if path not in listed else None
    for page, pair in listed.items():
        siblings.setdefault(Path(page).parent, []).append(pair[1] if pair else None)
    if len(listed) < 2:
        return None, {}, []
    site = {"file": "mkdocs.yml", "line": first, "end": last}
    missing = sorted(p for p in dirty & pages if p.startswith(folder) and p not in listed and p.endswith(".md"))
    gaps = []
    if missing and base and not base.startswith("-"):
        try:
            if len(missing) > 32 or sum(map(len, missing)) > 4096:
                limits.add("site_navigation_unverified")
                return site, listed, []
            prior = ports.vcs().run(root, "--literal-pathspecs", "ls-tree", "-z", "--name-only",
                                    base, "--", *missing)
            added = set(missing).difference(prior.split("\0"))
        except (ports.VcsError, OSError, ValueError):
            limits.add("site_navigation_unverified")
            added = set()
        for path in missing:
            if path not in added:
                continue
            peers = siblings.get(Path(path).parent, [])
            group = peers[0] if len(peers) >= 2 and peers[0] and len(set(peers)) == 1 else first
            gaps.append((path, group))
    return site, listed, gaps
