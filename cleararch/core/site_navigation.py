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
    plugins = data.get("plugins")
    delegated = [plugin["literate-nav"] for plugin in plugins
                 if isinstance(plugin, dict) and "literate-nav" in plugin] if isinstance(plugins, list) else []
    index = delegated[0].get("nav_file") if len(delegated) == 1 and isinstance(delegated[0], dict) else None
    return folder.rstrip("/") + "/", start, rows[-1], entries, index


def _indexes(facts, pages, entries, folder, index):
    """A single contiguous list is a reading aid, not permission to rewrite it."""
    if not isinstance(index, str) or not re.fullmatch(r"[\w-]+\.md", index):
        return {}
    sources = {}
    for value, line, _ in entries:
        if value.endswith("/") and folder + value + index in pages:
            path = folder + value + index
            sources[path] = line if path not in sources else None
    if not sources:
        return {}
    items, links = set(), {}
    for f in facts:
        name = f["file"]
        if name not in sources:
            continue
        n, d = f["line"], f["detail"]
        if f["kind"] == "doc.unit" and d["type"] == "item":
            if n != d["end"] or d.get("section_role"):
                sources[name] = None
            items.add((name, n))
        if f["kind"] == "doc.link":
            dest = d.get("target")
            if ((name, n) in links or d.get("role") != "navigation" or d.get("status") != "resolved"
                    or dest not in pages or dest == name or d.get("fragment")
                    or Path(dest).parent != Path(name).parent):
                dest = None
            links[name, n] = dest
    lists = {}
    for name, n in items:
        lists.setdefault(name, {})[n] = links.get((name, n))
    result = {}
    for name, rows in lists.items():
        if (sources[name] and 2 <= len(rows) <= 128 and max(rows) - min(rows) + 1 == len(rows)
                and all(rows.values()) and len(set(rows.values())) == len(rows)):
            result[Path(name).parent] = (name, sources[name], rows)
    return result


def inspect(root, pages, dirty, base, limits, facts):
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
    folder, first, last, entries, index = parsed
    pages = set(pages)
    listed, siblings = {}, {}
    for value, line, group in entries:
        if value.startswith(("*", "&", "!")) or "/../" in value or "/./" in value:
            return None, {}, []
        path = folder + value.removeprefix("./")
        if path not in pages:
            continue
        listed[path] = (line, group) if path not in listed else None
    indexes = _indexes(facts, pages, entries, folder, index)
    for name, line, rows in indexes.values():
        listed.setdefault(name, (line, line))
        for dest in rows.values():
            listed[dest] = (line, line) if dest not in listed else None
    for page, pair in listed.items():
        siblings.setdefault(Path(page).parent, []).append(pair[1] if pair else None)
    if len(listed) < 2:
        return None, {}, []
    site = {"file": "mkdocs.yml", "line": first, "end": last}
    delegated = {folder + value for value, _, _ in entries if value.endswith("/")}
    if indexes:
        site["indexes"] = indexes
    missing = sorted(p for p in dirty & pages if p.startswith(folder) and p not in listed and p.endswith(".md")
                     and (Path(p).parent in indexes or not any(p.startswith(d) for d in delegated)))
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
            if Path(path).parent in indexes and group != indexes[Path(path).parent][1]:
                continue
            gaps.append((path, group))
    return site, listed, gaps


def attach(result, site, listed, rows, *, search=False):
    if not site:
        return
    indexes = site.get("indexes", {})
    summary = {k: v for k, v in site.items() if k != "indexes"}
    locations = {}
    for row in rows:
        path = row["file"]
        pair = listed.get(path)
        if path in locations or not pair and row.get("action") != "review_site_navigation":
            continue
        position = {}
        if pair:
            position["site_line"], position["site_group"] = pair
        index = indexes.get(Path(path).parent)
        if index and index[1] == position.get("site_line", row.get("site_group")):
            name, _, links = index
            position["index_file"] = name
            position["index_start"], position["index_end"] = min(links), max(links)
            for n, target in links.items():
                if target == path:
                    position["index_line"] = n
                    break
        if search:
            locations[path] = position
        else:
            row.update(position)
        result["site_navigation"] = summary
    if locations:
        summary["pages"] = locations
