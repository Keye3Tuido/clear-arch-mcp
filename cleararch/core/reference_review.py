"""Compare resources in an edited page with its Git base. Never return old destinations."""
import re

from cleararch.domain import documents

from . import ports


def previous(root, base, paths, *, missing=None, supplemental=()):
    """Read bounded historical document facts without writing to the parse cache."""
    if not paths:
        return {}
    if len(paths) > 4 or sum(map(len, paths)) > 4096 or base.startswith("-"):
        return None
    try:
        run = ports.vcs().run
        extra = set(sorted(set(supplemental) - set(paths))[:4 - len(paths)])
        if sum(map(len, extra)) + sum(map(len, paths)) > 4096:
            extra.clear()
        # Query paths only. Never read the target blobs as part of link ranking.
        args = "--literal-pathspecs", "ls-tree", "-lz", base or "HEAD", "--"
        try:
            listing = run(root, *args, *sorted(set(paths).union(missing or (), extra)))
        except (ports.VcsError, OSError, ValueError):
            if not missing and not extra:
                raise
            if missing is not None:
                missing.clear()
            listing = run(root, *args, *sorted(paths))
        objects = {}
        result = {}
        remaining = 1024 * 1024
        for item in filter(None, listing.split("\0")):
            meta, path = item.split("\t", 1)
            if missing is not None:
                missing.discard(path)
            if path in paths or path in extra:
                objects[path] = meta
        # Removed resources and anchors have first claim on both file and byte limits.
        for path in sorted(objects, key=lambda p: (p in extra, p)):
            try:
                mode, kind, oid, size = objects[path].split()
                if kind != "blob" or mode == "120000" or int(size) > remaining:
                    if path in extra:
                        continue
                    return None
                remaining -= int(size)
                raw = run(root, "cat-file", "blob", oid).encode("utf-8", "surrogateescape")
                snapshot = ports.plugins().document_preview(root, path, raw)
                if snapshot.notes:
                    if path in extra:
                        continue
                    return None
                result[path] = snapshot.facts
            except (ports.VcsError, ports.PluginError, OSError, ValueError):
                if path not in extra:
                    raise
        return result
    except (ports.VcsError, ports.PluginError, OSError, ValueError):
        return None


def relevant(row):
    """Screen diff lines only. Interpret markup with the same parser as the current file."""
    if row.startswith("-") and any(token in row.lower() for token in (
            "[", "]", "{*", "<", "://", "mailto:", "src", "href", "poster", "data=")):
        return True
    return any(token in row for token in ("\x60\x60\x60", "~~~", "<!--", "-->"))


def _references(facts):
    refs = {}
    for f in facts:
        if f["kind"] != "doc.link":
            continue
        if key := documents.resource_identity(f["file"], f["detail"]):
            refs.setdefault(key, f["line"])
            if f["detail"].get("syntax") == "include" and f["detail"].get("highlight"):
                refs.setdefault(("highlight", key[1], ""), f["line"])
            if f["detail"].get("syntax") == "include" and f["detail"].get("selected_lines"):
                refs.setdefault(("selected_lines", key[1], ""), f["line"])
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


def _base_missing(prior, current, hunks, lengths, missing):
    """Defer only links with the same destination and no tracked file at the base."""
    matches = set()
    for name, links in current.items():
        if not links or name not in hunks or len(hunks[name]) > 128 or len(prior[name]) > 8192:
            continue
        candidates = {(f["line"], d["raw"], d["syntax"], d["role"]): d["target"] for f in links
                      if (d := f["detail"]).get("status") == "missing-file"
                      and d["role"] in ("navigation", "destination")
                      and d["syntax"] != "wiki" and d.get("target") in missing}
        if not candidates or len(candidates) > 256 or len(links) > 512:
            continue
        for f in prior[name]:
            d = f["detail"]
            if f["kind"] != "doc.link" or d["role"] not in ("navigation", "destination"):
                continue
            # Don't conflate a deleted link with a new occurrence on a nearby line.
            if any(at <= f["line"] < at + count and (count != 1 or size != 1)
                   for at, count, _, size in hunks[name]):
                continue
            line = _position(f["line"], hunks[name], lengths[name])
            if target := candidates.get((line, d["raw"], d["syntax"], d["role"])):
                matches.add((name, line, target, d["role"]))
    return matches


def _unchanged_links(prior, current, hunks, lengths):
    """Map intact source lines only. A removed reference definition can change an untouched line."""
    for name, links in current.items():
        if name not in hunks or len(hunks[name]) > 128 or len(prior[name]) > 8192 or len(links) > 512:
            continue
        old = {}
        for f in prior[name]:
            if f["kind"] != "doc.link":
                continue
            at, d = f["line"], f["detail"]
            if any(start <= at < start + count for start, count, _, _ in hunks[name]):
                continue
            line = _position(at, hunks[name], lengths[name])
            old.setdefault(line, []).append((d["raw"], d["syntax"], d["role"]))
        now = {}
        for f in links:
            d = f["detail"]
            now.setdefault(f["line"], []).append((d["raw"], d["syntax"], d["role"]))
        for line, row in now.items():
            if old.get(line) == row:
                yield name, line


def _route(raw):
    """Compare plain documentation paths only. A fragment may already name a subtopic."""
    if len(raw) > 1024:
        return None
    match = re.fullmatch(r"https?://([a-zA-Z0-9.-]+)/([\w./-]+)", raw)
    if not match:
        return None
    parts = match[2].removesuffix("/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    if parts[0] == "docs":
        parts.pop(0)
    if parts and re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){0,3}", parts[0]):
        parts.pop(0)
    if not parts:
        return None
    parts[-1] = parts[-1].removesuffix(".html")
    if parts[-1] in ("", "index", "overview"):
        return None
    return match[1].lower(), parts


def _scope_changes(name, old, links, hunks, length, replacements, limits):
    """Pair one unchanged use per line, even if its reference definition moved."""
    if len(hunks) > 128 or len(old) > 8192 or len(links) > 512:
        limits.add("link_scope_budget")
        return
    uses, definitions = {}, {}
    for f in links:
        d = f["detail"]
        if d["role"] == "destination":
            definitions.setdefault(d["raw"], []).append(f["line"])
        else:
            uses.setdefault(f["line"], []).append(d)
    seen = set()
    for f in old:
        d, at = f["detail"], f["line"]
        if (f["kind"] != "doc.link" or d["role"] != "navigation"
                or d["syntax"] not in ("reference", "inline") or not d["raw"].startswith(("http://", "https://"))):
            continue
        line = _position(at, hunks, length)
        if (len(uses.get(line, ())) != 1
                or any(a <= line <= b for a, b in replacements.excluded.get(name, ()))):
            continue
        current, = uses[line]
        raw = current["raw"]
        if (current["role"] != "navigation" or current["syntax"] != d["syntax"]
                or raw == d["raw"] or raw in seen):
            continue
        row = dict(file=name, line=line, action="review_link_scope", base_line=at, status="candidate")
        if d["syntax"] == "reference":
            if (any(start <= at < start + count for start, count, _, _ in hunks)
                    or len(definitions.get(raw, ())) != 1):
                continue
            row["definition_line"] = definitions[raw][0]
        else:
            pair = replacements.pairs.get((name, line))
            if (not pair or pair[2] != at or pair[0].count(d["raw"]) != 1
                    or pair[0].replace(d["raw"], raw) != pair[1]):
                continue
        before, after = _route(d["raw"]), _route(raw)
        if before and after and before[0] == after[0] and before[1] == after[1][:-1]:
            if len(seen) >= 16:
                limits.add("link_scope_budget")
                return
            seen.add(raw)
            yield row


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
    # Optional ranking must never consume the budget for removed resources or anchors.
    if not hunks and not broken:
        return
    optional = not names and not broken
    missing, pages, incoming, unresolved = set(), set(), {}, set()
    for f in facts:
        if f["kind"] != "doc.link":
            continue
        d = f["detail"]
        if (d.get("target") in hunks and d.get("status") == "missing-anchor"
                and d["role"] in ("navigation", "destination") and d["syntax"] != "wiki"):
            links = incoming.setdefault(d["target"], [])
            if len(links) < 512:
                links.append(f)
        if f["file"] not in hunks:
            continue
        if d.get("status") == "missing-definition" and d["syntax"] == "reference":
            unresolved.add(f["file"])
        if (d.get("status") == "missing-file" and d["role"] in ("navigation", "destination")
                and d["syntax"] != "wiki" and d.get("target") and "\0" not in d["target"]):
            missing.add(d["target"])
            pages.add(f["file"])
            if len(missing) > 128:
                break
    if len(missing) > 128 or sum(map(len, missing)) > 4096:
        missing.clear()
    if optional:
        names = pages if missing and len(pages) <= 4 else set()
        if not names:
            names = set(sorted(unresolved | incoming.keys(), key=lambda p: (-len(incoming.get(p, ())), p))[:4])
        if not names:
            return
    extra = sorted(broken.keys() - names)
    if len(names) + len(extra) > 4:
        limits.add("reference_unverified")
    names = names.union(extra[:max(0, 4 - len(names))])
    spare = (pages if missing else set()).union(incoming, unresolved)
    prior = previous(root, base, names, missing=missing, supplemental=spare)
    if prior is None or not names <= prior.keys():
        if not optional:
            limits.add("reference_unverified")
        return
    current = {name: [] for name in prior}
    lengths = {}
    for f in facts:
        if f["file"] in current:
            if f["kind"] == "doc.file":
                lengths[f["file"]] = f["detail"]["lines"]
            elif f["kind"] == "doc.link":
                current[f["file"]].append(f)
    if missing:
        replacements.base_missing = _base_missing(prior, current, hunks, lengths, missing)
    intact = set(_unchanged_links(prior, current, hunks, lengths)) if unresolved or incoming else set()
    replacements.base_unresolved = {(name, f["line"]) for name in unresolved for f in current.get(name, ())
                                    if f["detail"].get("status") == "missing-definition"
                                    and (name, f["line"]) in intact}
    for name in prior.keys() & (broken.keys() | incoming.keys()):
        index = documents.Index(prior[name], {name})
        for f in broken.get(name, incoming.get(name, ())):
            d = f["detail"]
            old = index.bind(f["file"], d)
            if old.get("target") != name:
                continue
            key = f["file"], f["line"], name, d["fragment"]
            if old.get("target_line"):
                replacements.lost_anchors[key] = old["target_line"]
            elif (old.get("status") == "missing-anchor" and d["role"] in ("navigation", "destination")
                  and d["syntax"] != "wiki"):
                if (f["file"], f["line"]) in intact:
                    replacements.base_missing_anchors.add(key)
                elif f["file"] not in hunks:
                    replacements.incoming_anchors.add(key)
    if optional:
        return
    for name in sorted(names):
        before = _references(prior[name])
        after = _references(current[name])
        if any(k[0] == "external" for k in before):
            yield from _scope_changes(name, prior[name], current[name], hunks[name], lengths[name], replacements, limits)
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
