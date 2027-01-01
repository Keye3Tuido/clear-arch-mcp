"""Check a documented method's explicit parameter list against an additive Python change."""
import ast
import re

from .return_contracts import manual_prefix


_TITLE = re.compile(r"`?([A-Z]\w{1,63})?\.([A-Za-z]\w{1,63})\(\)`?")
_ARG = re.compile(r"\s+([A-Za-z]\w{1,63})(?::[^=#]{1,200})?\s*=[^=]{1,128},\s*$")
_SIGNATURE = re.compile(r"(?:(\w+)\.)?([A-Za-z]\w{1,63})\(([^()]{1,768})\)")
_PARAM = re.compile(r"([A-Za-z]\w{0,63})(?:\s*=\s*(?:[\w.-]+|'[^']*'|\"[^\"]*\"))?")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def observe(files, path, oid, text, previous):
    if len(text) > 512 or len(files) >= 5:
        return
    if arg := _ARG.fullmatch(text):
        if len(previous) <= 512 and (prior := _ARG.fullmatch(previous)) and prior[1] == arg[1]:
            return
        files[path] = oid
    elif re.match(r"\s+(?:async )?def \w+\(self,", text):
        files[path] = oid


def include(files, candidates, facts, public, limits):
    if not files or not any(f["kind"] == "doc.unit" and f["detail"]["type"] == "heading"
                            and _TITLE.fullmatch(f["detail"]["title"]) and public(f["file"]) for f in facts):
        return
    cap = 2 if any(primary for _, primary in candidates.values()) else 4
    extra = files.keys() - candidates.keys()
    if extra and len(candidates) + len(extra) > cap:
        limits.add("signature_budget")
        return
    for path in sorted(extra):
        candidates[path] = files[path], False


def _methods(cls):
    result = {}
    for fn in cls.body:
        if isinstance(fn, _FUNCTION) and not fn.name.startswith("_"):
            result[fn.name] = None if fn.name in result or fn.decorator_list else fn
    return result


def _params(fn):
    args = fn.args
    if (args.posonlyargs or args.vararg or not args.args or args.args[0].arg != "self"
            or any(len(arg.arg) > 64 for arg in args.args + args.kwonlyargs)):
        return {}
    return {arg.arg: arg.lineno for arg in args.args[1:] + args.kwonlyargs if not arg.arg.startswith("_")}


def additions(path, old, new):
    for owner, cls in new.items():
        if not isinstance(cls, ast.ClassDef) or not isinstance(old.get(owner), ast.ClassDef):
            continue
        previous = _methods(old[owner])
        for method, fn in _methods(cls).items():
            if not fn or not previous.get(method):
                continue
            before, after = _params(previous[method]), _params(fn)
            if 3 <= len(before) < len(after) <= 32 and before.keys() < after.keys():
                yield owner, method, path, fn.lineno, tuple(after.items()), frozenset(before)


def _sections(facts, public):
    stack, page = [], None
    for f in facts:
        d = f["detail"]
        if f["kind"] != "doc.unit" or d["type"] != "heading":
            continue
        if page != f["file"]:
            stack, page = [], f["file"]
        while stack and stack[-1][0] >= d["level"]:
            stack.pop()
        skipped = bool(d.get("section_role") or stack and stack[-1][2])
        if not skipped and public(page):
            yield page, f["line"], stack[-1][1] if stack else "", d
        stack.append((d["level"], d["title"].strip("`"), skipped))


def locations(facts, signatures, public):
    result = {}
    if not signatures:
        return result
    sources, matches = {}, {}
    for row in signatures:
        key = row[:2]
        sources[key] = None if key in sources else row
    for page, line, parent, d in _sections(facts, public):
        if title := _TITLE.fullmatch(d["title"]):
            key = title[1] or parent, title[2]
            if source := sources.get(key):
                prefix = manual_prefix(page)
                if not prefix or source[2].startswith(prefix + "/"):
                    matches[key] = None if key in matches else (page, line, source)
    for match in matches.values():
        if match:
            page, line, source = match
            result.setdefault(page, {})[line] = (source, [])
    active = {}
    for f in facts:
        page, d, line = f["file"], f["detail"], f["line"]
        if page not in result or f["kind"] != "doc.unit":
            continue
        if d["type"] == "heading":
            active[page] = line
        elif ((heading := active.get(page)) in result[page] and 0 < line - heading <= 9
              and d["type"] in ("paragraph", "quote", "opaque") and d["end"] == line):
            result[page][heading][1].append(line)
    return result


def _names(raw, owner, method):
    text = raw.strip().removeprefix(">").strip()
    if text.startswith("<code>") and text.endswith("</code>"):
        text = text[6:-7].replace("<strong>", "").replace("</strong>", "")
    elif text.startswith("`") and text.endswith("`"):
        text = text[1:-1]
    match = _SIGNATURE.fullmatch(text)
    if not match or match[2] != method or match[1] and match[1].casefold() != owner.casefold():
        return
    names = []
    body = match[3]
    if body.startswith("*") and body.endswith("*"):
        body = body[1:-1]
    for part in body.split(","):
        if part.strip() == "*":
            continue
        param = _PARAM.fullmatch(part.strip())
        if not param or param[1] in names:
            return
        names.append(param[1])
    return names


def evidence(page, lines, locations):
    for (owner, method, path, at, items, before), positions in locations.values():
        for line in positions:
            if line > len(lines):
                break
            raw = lines[line - 1]
            if raw.lstrip().startswith(("#", "```", "~~~", "<!--")):
                break
            if len(raw) > 1024 or not (names := _names(raw, owner, method)):
                continue
            if len(before.intersection(names)) < 3 or [key for key, _ in items if key in names] != names:
                break
            missing = [key for key, _ in items if key not in names]
            if missing:
                new = [key for key in missing if key not in before]
                prior = [key for key in missing if key in before]
                peers = [items[i - 1][1] for i, (key, _) in enumerate(items)
                         if i and key not in before and items[i - 1][0] in before]
                yield page, line, dict(target=path, target_line=at, edited_name=owner + "." + method,
                                       missing_keys=new, prior_omissions=prior, peer_lines=peers[:3]), "method_signature"
            break


def edited_headings(facts, manuals, lines, symbols, public, allowed, read, files, limits):
    """Check explicitly edited instance signatures only against a unique current class."""
    requests = {}
    for page, line, owner, d in _sections(facts, public):
        title = d["title"].strip("`").removeprefix(".")
        if (page not in manuals or (page, line) not in lines or not re.fullmatch(r"[A-Z]\w{1,63}", owner)
                or not (match := _SIGNATURE.fullmatch(title)) or match[1] or not match[3].startswith("self,")):
            continue
        if len(requests) >= 16:
            limits.add("signature_budget")
            return
        names = _names(title, owner, match[2])
        if names and names[0] == "self" and not match[2].startswith("_"):
            requests[page, line] = owner, match[2], names[1:]
    if not requests:
        return
    owners = {v[0] for v in requests.values()}
    paths = {}
    for symbol in symbols:
        if symbol.name in owners and symbol.file.endswith(".py"):
            paths[symbol.name] = None if symbol.name in paths else symbol.file
    parsed = {}
    for (page, line), (owner, method, names) in requests.items():
        path, prefix = paths.get(owner), manual_prefix(page)
        if not path or not allowed(path) or prefix and not path.startswith(prefix + "/"):
            continue
        if path not in files:
            if len(files) >= 4:
                limits.add("signature_budget")
                return
            files[path] = read(path).decode("utf-8-sig", "replace").splitlines()
        if path not in parsed:
            parsed[path] = {}
            try:
                for cls in ast.parse("\n".join(files[path])).body:
                    if isinstance(cls, ast.ClassDef) and cls.name in owners:
                        parsed[path][cls.name] = _methods(cls)
            except (SyntaxError, ValueError, RecursionError):
                limits.add("signature_unverified")
            if not files[path]:
                limits.add("signature_unverified")
        fn = parsed[path].get(owner, {}).get(method)
        if fn and (params := _params(fn)) and len(params) <= 32:
            if names == [k for k in params if k in names] and len(names) < len(params):
                yield dict(file=page, line=line, action="review_method_signature", status="candidate",
                           target=path, target_line=fn.lineno, edited_name=owner + "." + method,
                           missing_keys=[], prior_omissions=[], peer_lines=[], touches_edit=True,
                           absent_parameters=[k for k in params if k not in names])
