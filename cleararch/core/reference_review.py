"""Compare resources in an edited page with its Git base. Never return old destinations."""
from cleararch.domain import documents

from . import ports


def previous(root, base, paths):
    """Read bounded historical document facts without writing to the parse cache."""
    if not paths:
        return {}
    if len(paths) > 4 or sum(map(len, paths)) > 4096 or base.startswith("-"):
        return None
    try:
        run = ports.vcs().run
        listing = run(root, "--literal-pathspecs", "ls-tree", "-lz", base or "HEAD", "--", *sorted(paths))
        objects = []
        remaining = 1024 * 1024
        for item in filter(None, listing.split("\0")):
            meta, path = item.split("\t", 1)
            mode, kind, oid, size = meta.split()
            if kind != "blob" or mode == "120000" or int(size) > remaining:
                return None
            remaining -= int(size)
            objects.append((path, oid))
        result = {}
        for path, oid in objects:
            raw = run(root, "cat-file", "blob", oid).encode("utf-8", "surrogateescape")
            snapshot = ports.plugins().document_preview(root, path, raw)
            if snapshot.notes:
                return None
            result[path] = snapshot.facts
        return result
    except (ports.VcsError, ports.PluginError, OSError, ValueError):
        return None


def relevant(row):
    """Screen diff lines only. Interpret markup with the same parser as the current file."""
    if row.startswith("-") and any(token in row.lower() for token in (
            "[", "]", "<", "://", "mailto:", "src", "href", "poster", "data=")):
        return True
    return any(token in row for token in ("\x60\x60\x60", "~~~", "<!--", "-->"))


def _references(facts):
    refs = {}
    for f in facts:
        if f["kind"] != "doc.link":
            continue
        if key := documents.resource_identity(f["file"], f["detail"]):
            refs.setdefault(key, f["line"])
    return refs


def _position(line, hunks, length):
    shift = 0
    for old, count, new, size in hunks:
        if old > line or not count and old == line:
            break
        if line < old + count:
            return max(1, min(length, new if size else new + 1))
        shift += size - count
    return max(1, min(length, line + shift))


def review(root, base, facts, names, hunks, limits, replacements):
    # Deleting a heading can break a link whose own line never changed.
    removed = replacements.anchor_pages
    broken = {}
    if removed:
        for f in facts:
            d = f["detail"]
            if (f["kind"] == "doc.link" and d.get("status") == "missing-anchor"
                    and d.get("target") in removed):
                broken.setdefault(d["target"], []).append(f)
    if not names and not broken:
        return
    extra = sorted(broken.keys() - names)
    if len(names) + len(extra) > 4:
        limits.add("reference_unverified")
    names = names.union(extra[:max(0, 4 - len(names))])
    prior = previous(root, base, names)
    if prior is None or names != prior.keys():
        limits.add("reference_unverified")
        return
    current = {name: [] for name in names}
    lengths = {}
    for f in facts:
        if f["file"] in names:
            if f["kind"] == "doc.file":
                lengths[f["file"]] = f["detail"]["lines"]
            elif f["kind"] == "doc.link":
                current[f["file"]].append(f)
    for name in sorted(names):
        if name in broken:
            index = documents.Index(prior[name], {name})
            for f in broken[name]:
                d = f["detail"]
                old = index.bind(f["file"], d)
                if old.get("target") == name and old.get("target_line"):
                    key = f["file"], f["line"], name, d["fragment"]
                    replacements.lost_anchors[key] = old["target_line"]
        before = _references(prior[name])
        after = _references(current[name])
        missing = before.keys() - after.keys()
        if not missing:
            continue
        lines = sorted({before[k] for k in missing})
        counts = {}
        for kind, *_ in missing:
            counts[kind] = counts.get(kind, 0) + 1
        row = {"file": name, "line": _position(lines[0], hunks[name], lengths[name]),
               "action": "review_removed_references", "base_lines": lines[:4], "removed": dict(sorted(counts.items())),
               "touches_edit": True}
        if len(lines) > 4:
            row["additional_base_lines"] = len(lines) - 4
        yield row
        for key, at in before.items():
            kind, raw, _ = key
            if (key not in missing or kind != "external" or not raw.startswith(("https://", "http://"))
                    or "/" not in raw.split("://", 1)[1].rstrip("/")):
                continue
            if len(replacements.links) >= 32:
                limits.add("document_edit_budget")
                break
            replacements.links.setdefault(raw, (name, _position(at, hunks[name], lengths[name])))
