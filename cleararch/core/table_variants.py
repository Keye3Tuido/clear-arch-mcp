"""Locate conditional resource substitutions in simple keyed manual tables."""
import ast
import re


def _variant(node):
    if not isinstance(node, ast.If) or node.orelse or len(node.body) != 1:
        return None
    test, write = node.test, node.body[0]
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
            and isinstance(write, ast.Assign) and len(write.targets) == 1):
        return None
    read, dest = test.left, write.targets[0]
    if not (isinstance(read, ast.Call) and isinstance(read.func, ast.Attribute) and read.func.attr == "get"
            and isinstance(read.func.value, ast.Name) and len(read.args) == 1 and not read.keywords
            and isinstance(dest, ast.Subscript) and isinstance(dest.value, ast.Name)
            and read.func.value.id == dest.value.id):
        return None
    values = read.args[0], dest.slice, test.comparators[0], write.value
    if not all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in values):
        return None
    key, other, old, new = (v.value for v in values)
    if (key == other and key.isidentifier() and old != new and
            all(re.fullmatch(r"[\w-]{1,80}\.\w{1,12}", v) for v in (old, new))):
        return key, old, new
    return None


def changes(candidates, read, limits):
    result = []
    for path, numbers in candidates.items():
        try:
            raw = read(path)
            if not raw:
                limits.add("variant_unverified")
                continue
            tree = ast.parse(raw)
        except (SyntaxError, ValueError, RecursionError, OSError):
            limits.add("variant_unverified")
            continue
        flags = {}
        for parent in ast.walk(tree):
            if isinstance(parent, ast.If) and len(parent.body) == 1 and isinstance(parent.body[0], ast.If):
                test = parent.test
                if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
                    test = test.values[-1]
                if isinstance(test, (ast.Attribute, ast.Name)):
                    flags[parent.body[0]] = test.attr if isinstance(test, ast.Attribute) else test.id
        for node in ast.walk(tree):
            if (isinstance(node, ast.If) and node.lineno in numbers and node.end_lineno == node.lineno + 1
                    and (variant := _variant(node))):
                result.append((path, node.lineno, *variant, flags.get(node)))
    return result


def _cells(line):
    if len(line) > 2048 or "\\" in line or line.count("|") > 17:
        return []
    parts = line.strip().removeprefix("|").removesuffix("|").split("|")
    if any(p.count("`") % 2 for p in parts):
        return []
    return [p[1:-1] if p.startswith("`") and p.endswith("`") and p.count("`") == 2 else p
            for p in (part.strip() for part in parts)]


def _paired(left, right, flag):
    if not flag:
        return False
    suffix = flag + "=False"
    prefix, match, tail = left.rpartition(suffix)
    return (match and tail in ("", "`") and (not prefix or prefix[-1] in " `(")
            and right == prefix + flag + "=True" + tail)


def evidence(page, lines, indexed, variants):
    """Compare siblings only within a single table. Different cells may be intentional."""
    for start in sorted(indexed):
        if start - 1 in indexed or start + 2 not in indexed:
            continue
        header, divider = _cells(lines[start - 1]), _cells(lines[start])
        if (len(header) < 2 or len(header) != len(divider) or len(set(header)) != len(header)
                or not all(re.fullmatch(r":?-+:?", v) for v in divider)):
            continue
        for path, number, key, old, new, flag in variants:
            if key not in header:
                continue
            col = header.index(key)
            rows = {}
            at = start + 2
            while at in indexed:
                cells = _cells(lines[at - 1])
                if len(cells) != len(header) or cells[col] in rows:
                    rows.clear()
                    break
                if cells[col] in (old, new):
                    rows[cells[col]] = at, cells
                at += 1
            if old not in rows:
                continue
            ref, original = rows[old]
            info = dict(target=path, target_line=number, header_line=start, key_column=col + 1,
                        reference_line=ref)
            line = ref
            if new in rows:
                line, candidate = rows[new]
                changed = [i + 1 for i, value in enumerate(original)
                           if i != col and value != candidate[i] and not _paired(value, candidate[i], flag)]
                if flag and not any(_paired(value, candidate[i], flag)
                                    for i, value in enumerate(original) if i != col):
                    info["verify_condition"] = True
                if not changed and "verify_condition" not in info:
                    continue
                info["changed_columns"] = changed
            yield page, line, info, "table_variant"
