"""Connect additions to public defaults with documented sibling options."""
from pathlib import Path
import re

from . import navigation, ports, project_metadata, yamlsubset


def _keys(text):
    if len(text.splitlines()) > 512:
        raise ValueError("oversized defaults")
    data = yamlsubset.loads(text)
    if not isinstance(data, dict) or len(data) > 128:
        raise ValueError("expected a small mapping")
    return {k for k in data if re.fullmatch(r"[a-zA-Z]\w{1,63}", k) and navigation.public_manual(k)}


def _active_theme(root, owner):
    # Only inspect the top-level selection. Other sections can contain plugins
    # and custom YAML tags which must not be evaluated.
    raw = ports.storage().source(root, Path("mkdocs.yml"), 32768)
    try:
        rows = raw.decode("utf-8-sig").splitlines()
    except UnicodeError:
        return None
    starts = [i for i, row in enumerate(rows) if row.startswith("theme:")]
    if len(starts) != 1:
        return None
    start, = starts
    if not re.fullmatch(r"theme:\s*(?:#.*)?", rows[start]):
        return None
    selected = []
    for row in rows[start + 1:]:
        if not row.strip() or row.lstrip().startswith("#"):
            continue
        if not row.startswith(" "):
            break
        selected.append(row)
    try:
        theme = yamlsubset.loads("\n".join(selected))
    except (ValueError, RecursionError):
        return None
    return start + 1 if isinstance(theme, dict) and theme.get("name") == owner else None



def _sections(facts, owner):
    sections, current = [], {}
    for f in facts:
        name, line, d = f["file"], f["line"], f["detail"]
        if f["kind"] == "doc.unit" and d["type"] == "heading":
            current.pop(name, None)
            if (not d.get("section_role") and d["title"].strip("\x60") == owner
                    and navigation.public_manual(name)):
                current[name] = (name, line, {}, [], [])
                sections.append(current[name])
        elif name in current:
            _, _, keys, assets, examples = current[name]
            if f["kind"] == "doc.unit":
                if "option_key" in d:
                    keys[d["option_key"]] = line
                elif d["type"] == "literal":
                    examples.append(line)
            elif (f["kind"] == "doc.link" and d.get("role") in ("embed", "asset")
                  and d.get("status") == "resolved" and navigation.public_manual(d["target"])):
                assets.append(line)
    return sections


def additions(root, base, dirty, facts, limits):
    paths = sorted(p for p in dirty if p.endswith(("/defaults.yml", "/defaults.yaml", "/mkdocs_theme.yml"))
                   and navigation.public_manual(p) and re.fullmatch(r"[\w./-]{1,256}", p)
                   and not any(part.lower() in {"test", "tests", "__tests__", "spec"} for part in Path(p).parts))
    if not paths or not base:
        return
    if len(paths) > 4:
        limits.add("manifest_budget")
        return
    for path in paths:
        owner = Path(path).parent.name
        if sum(Path(p).parent.name == owner for p in paths) != 1:
            continue
        sections = _sections(facts, owner)
        if not any(len(s[2]) >= 2 for s in sections):
            continue
        pair = project_metadata.manifest_pair(root, base, path, _keys, limits, 32768)
        if not pair:
            continue
        old, new = pair
        if not old < new:
            continue
        if len(new - old) > 16:
            limits.add("manifest_budget")
            continue
        matches = [s for s in sections if len(old.intersection(s[2])) >= 2]
        if len(matches) != 1:
            continue
        name, heading, keys, assets, examples = matches[0]
        missing = sorted(new - old - keys.keys())
        if not missing:
            continue
        row = {"file": name, "line": heading, "action": "review_option_list", "target": path,
               "missing_keys": missing, "peer_lines": sorted(keys[k] for k in old.intersection(keys))[:4]}
        for label, lines in (("asset_lines", assets), ("example_lines", examples)):
            if lines:
                row[label] = sorted(set(lines))[:4]
        if path.endswith("/mkdocs_theme.yml") and (line := _active_theme(root, owner)):
            row["site_theme_line"] = line
        yield row
