"""Locate references to former Python declarations and removed docstring sentences."""
import ast
import hashlib
import re


_INLINE = re.compile(r"`([a-zA-Z]\w{1,63})`")
_BOUNDARY = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])\s*|\n[ \t]*\n")
_DECL = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def reference(detail):
    if detail.get("syntax") == "reference" and detail.get("status") == "missing-definition":
        return detail["raw"]
    return None


def qualified(path, name):
    module = path.removesuffix(".py").removesuffix("/__init__").removeprefix("src/")
    parts = module.split("/")
    if all(part.isidentifier() and not part.startswith("_") for part in parts):
        return ".".join((*parts, name))
    return ""


def link_rows(facts, declarations, public):
    """Reference labels are case-folded by Markdown. Recheck the original spelling on disk."""
    by_label = {}
    for path, line, name in declarations:
        label = qualified(path, name)
        if label:
            key = label.casefold()
            by_label[key] = (path, line, label) if key not in by_label else None
    ignored = set()
    for f in facts:
        d = f["detail"]
        if f["kind"] == "doc.unit" and d.get("section_role"):
            ignored.add((f["file"], d["section"]))
    rows = {}
    for f in facts:
        if f["kind"] == "doc.link" and (target := by_label.get(reference(f["detail"]))) and public(f["file"]):
            rows.setdefault(f["file"], {}).setdefault(f["line"], set()).add(target)
    if ignored:
        for f in facts:
            if f["kind"] == "doc.unit" and f["file"] in rows and (f["file"], f["detail"]["section"]) in ignored:
                for n in range(f["line"], f["detail"]["end"] + 1):
                    rows[f["file"]].pop(n, None)
    return rows


def environment(tree):
    """Literal reads only. Never collect defaults, values or writes."""
    if not any(isinstance(n, ast.Import) and any(a.name == "os" and not a.asname for a in n.names)
               for n in tree.body):
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args and isinstance(node.func, ast.Attribute):
            owner, method = node.func.value, node.func.attr
            if method == "getenv":
                base = owner
            elif method == "get" and isinstance(owner, ast.Attribute) and owner.attr == "environ":
                base = owner.value
            else:
                continue
            key = node.args[0]
        elif (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
              and isinstance(node.value, ast.Attribute) and node.value.attr == "environ"):
            base, key = node.value.value, node.slice
        else:
            continue
        if (isinstance(base, ast.Name) and base.id == "os" and isinstance(key, ast.Constant)
                and isinstance(key.value, str) and re.fullmatch("[A-Z][A-Z0-9_]{2,63}", key.value)):
            names.add(key.value)
    return names


def sentences(body):
    for sentence in _BOUNDARY.split(body):
        text = " ".join(sentence.split())
        if not 24 <= len(text) <= 512 or not text.endswith((".", "!", "?", "。", "！", "？")):
            continue
        names = set(_INLINE.findall(text))
        if len(names) >= 2:
            yield hashlib.sha256(text.encode(errors="surrogatepass")).digest(), min(names)


def index(api):
    result = {}
    for name, node in api.items():
        declarations = [(name, node)]
        if isinstance(node, ast.ClassDef):
            declarations.extend((name + "." + child.name, child) for child in node.body
                                if isinstance(child, _DECL) and len(child.name) <= 64 and not child.name.startswith("_"))
        for owner, declaration in declarations:
            for digest, anchor in sentences(ast.get_docstring(declaration, clean=False) or ""):
                result[digest] = owner, anchor
    return result


def located(facts, public, changes):
    anchors = {anchor for _, _, anchor in changes}
    pages, ignored = set(), set()
    for f in facts:
        name, d = f["file"], f["detail"]
        if name not in public:
            continue
        if f["kind"] == "doc.mention" and d["name"] in anchors:
            pages.add(name)
        elif f["kind"] == "doc.unit" and d.get("section_role") in ("history", "example"):
            ignored.add((name, d["section"]))
    return pages, ignored
