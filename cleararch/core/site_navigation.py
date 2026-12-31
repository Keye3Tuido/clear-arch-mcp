"""Expose positions in explicit site navigation without publishing configuration text."""
from pathlib import Path
import re

from . import ports, yamlsubset


def _entries(items, positions, group, labels):
    for item in items:
        line = next(positions, None)
        if line is None:
            raise ValueError("missing navigation position")
        label = None
        if isinstance(item, dict) and len(item) == 1:
            label, item = next(iter(item.items()))
        if isinstance(item, list):
            yield from _entries(item, positions, line, labels)
        elif isinstance(item, str):
            if labels is not None and isinstance(label, str) and label.strip():
                labels[label] = (item, line) if label not in labels else None
            yield item, line, group
        else:
            raise ValueError("unsupported navigation item")


def _parse(raw, labels=None):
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
    entries = list(_entries(data["nav"], positions, start, labels))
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


def _externalized(root, base, folder, labels, entries, pages, limits):
    """Compare only uniquely labelled entries. Never fetch a destination."""
    external = {key: pair[1] for key, pair in labels.items()
                if pair and re.fullmatch(r"https?://[^/\s?#]+(?:[/?#][^\s]*)?", pair[0], re.I)}
    if not external or not base or base.startswith("-"):
        return
    run = ports.vcs().run
    prior = {}
    try:
        listing = run(root, "--literal-pathspecs", "ls-tree", "-lz", base, "--", "mkdocs.yml")
        if not listing:
            return
        mode, kind, oid, size = listing.partition("\t")[0].split()
        if mode not in ("100644", "100755") or kind != "blob" or int(size) > 32768:
            limits.add("site_navigation_unverified")
            return
        old = _parse(run(root, "cat-file", "blob", oid).encode(), prior)
    except (ports.VcsError, OSError, ValueError, RecursionError):
        limits.add("site_navigation_unverified")
        return
    if not old or old[0] != folder:
        limits.add("site_navigation_unverified")
        return

    def local(value):
        return value.partition("#")[0].partition("?")[0].removeprefix("./")

    retained = {local(value) for value, _, _ in entries}
    directories = tuple(value for value in retained if value.endswith("/"))
    previous = [local(value) for value, _, _ in old[3]]
    count = 0
    for key, line in external.items():
        if not (entry := prior.get(key)):
            continue
        path = entry[0].removeprefix("./")
        page = folder + path
        if page not in pages or path in retained or path.startswith(directories) or previous.count(path) != 1:
            continue
        if count >= 16:
            limits.add("site_navigation_unverified")
            break
        count += 1
        yield {"file": page, "line": 1, "action": "review_external_navigation",
               "target": "mkdocs.yml", "target_line": line, "touches_edit": True}


def inspect(root, pages, dirty, base, limits, facts, *, reviews=None, visible=None, option_pages=()):
    """Only use known public document paths. Never follow a path from YAML."""
    raw = ports.storage().source(root, Path("mkdocs.yml"), 32768)
    if not raw:
        return None, {}, []
    labels = {} if reviews is not None and "mkdocs.yml" in dirty else None
    try:
        parsed = _parse(raw, labels)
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
    if labels and visible:
        # Historical pages are outside ordinary edits but can lose their site entry.
        known = {f["file"] for f in facts if f["kind"] == "doc.file" and visible(f["file"])}
        reviews.extend(_externalized(root, base, folder, labels, entries, known, limits))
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
    # Only explicitly published option indexes qualify. Never treat these
    # names as new pages, or open files based on navigation values.
    if option_pages:
        for value, line, group in entries:
            page = folder + value.removeprefix("./")
            if page in option_pages:
                listed[page] = (line, group) if page not in listed else None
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
        if path in locations or not pair and row.get("action") not in (
                "review_site_navigation", "review_external_navigation"):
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
