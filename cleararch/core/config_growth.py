"""Review public configuration additions against the same parent in the manual."""
import ast
import re


_KEY = re.compile(r"[a-zA-Z]\w{1,63}")
_ROOT = {"config", "settings", "options"}
_CUE = re.compile(r"\b(?:config|settings|options)\.(?:get\(|[a-zA-Z]\w*\.[a-zA-Z])")
_MAPPING = re.compile(r"( *)([a-zA-Z][\w-]*):(?: +([^#]*?))?(?: +#.*)? *$")


def interesting(row):
    return _CUE.search(row)


def _read(node):
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        return None
    value = node.value
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "get"
            and isinstance(value.func.value, ast.Name) and value.func.value.id in _ROOT and value.args
            and isinstance(value.args[0], ast.Constant) and isinstance(value.args[0].value, str)
            and _KEY.fullmatch(value.args[0].value)):
        return value.func.value.id, value.args[0].value
    parts = []
    while isinstance(value, ast.Attribute) and _KEY.fullmatch(value.attr) and len(parts) < 5:
        parts.append(value.attr)
        value = value.value
    if len(parts) >= 2 and isinstance(value, ast.Name) and value.id in _ROOT:
        return value.id, ".".join(reversed(parts))
    return None


def index(tree):
    """Index full paths and preserve local ordering for direct sibling reads."""
    groups = {}
    for block in ast.walk(tree):
        if isinstance(block, (ast.Assign, ast.AnnAssign)):
            # A nested read still gives its full path, but it cannot establish
            # adjacency across branches or exception handlers.
            if (result := _read(block)) and "." in result[1]:
                groups.setdefault((None, result[0]), []).append((block.lineno, result[1]))
            continue
        if not isinstance(block, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in block.body:
            if (result := _read(node)) and "." not in result[1]:
                root, key = result
                groups.setdefault((getattr(block, "name", ""), root), []).append((node.lineno, key))
    return groups


def changes(old, new):
    previous = {key for rows in old.values() for _, key in rows}
    for owner, rows in new.items():
        known = {}
        for index, (_, term) in enumerate(old.get(owner, ())):
            known[term] = index if term not in known else None
        for i, (_, key) in enumerate(rows):
            if key in previous:
                continue
            if "." in key:
                yield key, "", ""
            elif 0 < i < len(rows) - 1:
                first, left = rows[i - 1]
                last, right = rows[i + 1]
                if last - first <= 5 and known.get(left) is not None and known[left] + 1 == known.get(right):
                    yield key, left, right


def locations(facts, public, changes):
    """Return section-level candidates and eligible code blocks for bounded verification."""
    headings, items, eligible = {}, {}, {}
    roots = {key.split(".")[0] for key, left, _ in changes if not left}
    for f in facts:
        name, at, d = f["file"], f["line"], f["detail"]
        if name not in public:
            continue
        if f["kind"] != "doc.unit":
            continue
        section = name, d["section"]
        if d["type"] == "heading":
            title = "" if d.get("section_role") else d["title"].strip("\x60")
            headings.setdefault(name, []).append((at, d["level"], title))
            if title in roots:
                eligible[section] = title
        elif "option_path" in d and section in eligible:
            items.setdefault(section, {})[d["option_path"]] = at
    evidence = []
    for key, left, right in changes:
        if left:
            for name, rows in headings.items():
                titles = [title for _, _, title in rows]
                if key in titles or titles.count(left) != 1 or titles.count(right) != 1:
                    continue
                i = titles.index(left)
                if titles.index(right) == i + 1 and rows[i][1] == rows[i + 1][1]:
                    evidence.append((name, rows[i][0], key, "config_neighbor"))
            continue
        parent = key.rpartition(".")[0]
        for (name, _), entries in items.items():
            peers = [at for term, at in entries.items() if term.rpartition(".")[0] == parent]
            if key not in entries and len(peers) >= 2:
                evidence.append((name, min(peers), key, "config_list"))
    return evidence, eligible


def example(lines, start, end, root, changes):
    """Read a closed YAML fence only for simple nested maps. Reject ambiguous indentation."""
    if end - start > 256 or not (m := re.fullmatch(
            r"( {0,3}(?:> ?)?)(\x60{3,}|~{3,}) *(?:ya?ml) *", lines[start - 1], re.I)):
        return
    prefix = m[1]
    if lines[end - 1].strip() != (prefix + m[2]).strip():
        return
    stack, keys = [], {}
    for at in range(start, end - 1):
        raw = lines[at]
        if not raw.startswith(prefix) or len(raw) > 1024:
            return
        text = raw[len(prefix):]
        if not text.strip() or text.lstrip().startswith("#"):
            continue
        row = _MAPPING.fullmatch(text)
        if not row or row[3] and not re.fullmatch(r"[\w.-]+", row[3]):
            return
        indent = len(row[1])
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if (indent and not stack) or len(stack) > 6:
            return
        if stack:
            if stack[-1][2] not in (None, indent):
                return
            stack[-1][2] = indent
        path = tuple(entry[1] for entry in stack) + (row[2],)
        if path in keys:
            return
        keys[path] = at + 1
        if not row[3]:
            stack.append([indent, row[2], None])
    for key, left, _ in changes:
        path = tuple(key.split("."))
        if not left and path[0] == root and path not in keys and path[:-1] in keys:
            if sum(p[:-1] == path[:-1] for p in keys) >= 2:
                yield keys[path[:-1]], key
