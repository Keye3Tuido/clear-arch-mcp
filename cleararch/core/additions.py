"""Locate places to review when a public interface changes. Never infer a dependency."""
import ast
import hashlib
from pathlib import Path
import re

from . import config_growth, option_scope, ports, python_methods, withdrawn


# One bounded result. Never retain source text or parsed trees between requests.
_LAST = None
_TRIGGER = re.compile(r"""^class [A-Z]\w*[:(]|['"][a-zA-Z][\w-]{1,48}['"]\s*:\s*[A-Z]\w*""")
_NAME = re.compile(r"[a-zA-Z]\w{1,63}")
_ENTRY = re.compile(r"""[a-zA-Z][\w-]{1,48}""")
_API = re.compile(r":::\s+([\w.]+)")


def interesting(row):
    return len(row) <= 2048 and (_TRIGGER.search(row) or config_growth.interesting(row)
                                 or row.lstrip().startswith("option(")
                                 or row.lstrip().startswith("@") and ".option(" in row)


def remember_declaration(removed, path, oid, line, limits):
    match = re.match(r"(?:class|(?:async )?def) ([a-zA-Z]\w{1,63})\s*[:(]", line)
    if match and (label := withdrawn.qualified(path, match[1])):
        if len(removed) >= 128:
            limits.add("declaration_budget")
        else:
            removed.setdefault(label.casefold(), set()).add((path, oid))


def include_references(candidates, removed, facts, public, limits):
    """Only spend source comparison budget on modules with matching reference labels."""
    if not removed:
        return
    # Extra files must not displace already budgeted comparisons.
    cap = 2 if any(primary for _, primary in candidates.values()) else 4
    for f in facts:
        if f["kind"] != "doc.link" or not (matches := removed.get(withdrawn.reference(f["detail"]))):
            continue
        if not public(f["file"]):
            continue
        if len(matches) != 1:
            limits.add("declaration_unverified")
            continue
        (path, oid), = matches
        if path not in candidates and len(candidates) >= cap:
            limits.add("declaration_budget")
        else:
            candidates.setdefault(path, (oid, False))


def _index(source):
    api, registries = {}, {}
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and _NAME.fullmatch(node.name):
            api[node.name] = node
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and (name := node.targets[0].id).isupper() and not name.startswith("_")
                and isinstance(node.value, ast.Dict) and 2 <= len(node.value.keys) <= 128):
            keys = set()
            for key, value in zip(node.value.keys, node.value.values):
                if (not isinstance(key, ast.Constant) or not isinstance(key.value, str)
                        or not _ENTRY.fullmatch(key.value) or not isinstance(value, ast.Name)
                        or not value.id[0].isupper()):
                    break
                keys.add(key.value)
            else:
                registries[name] = keys
    options = config_growth.index(tree) if config_growth.interesting(source) else {}
    env = withdrawn.environment(tree) if environment_read(source) else set()
    return api, registries, options, env, config_growth.command_index(tree) if ".option(" in source else {}


def environment_read(source):
    return "os.getenv" in source or "os.environ" in source


def _empty():
    return {}, [], (), (), (), (), (), (), (), ()


def compare(root, base, candidates, limits, loaded=None):
    """Give declaration and registry changes first use of the source budget."""
    global _LAST
    neighbors, groups, configs = {}, [], set()
    before, surviving = {}, set()
    scopes, declarations, commands, methods = [], [], [], []
    prior_env, current_env, flags = set(), set(), set()
    if not candidates:
        return _empty()
    primary = {path: oid for path, (oid, added) in candidates.items() if added}
    # Two pairs of 256 KiB files always fit. Larger mixed batches keep
    # the original comparison budget available for public additions.
    if primary and len(candidates) > max(2, len(primary)):
        candidates = primary
        limits.add("withdrawn_budget")
    else:
        candidates = {path: oid for path, (oid, _) in candidates.items()}
    if len(candidates) > 4:
        limits.add("addition_budget")
        return _empty()
    run = ports.vcs().run
    remaining = 1024 * 1024
    sources = {}
    for path in sorted(candidates):
        cap = min(262144, remaining)
        if loaded and path in loaded:
            raw = loaded[path] if len(loaded[path]) <= cap else b""
        else:
            raw = ports.storage().source(root, Path(path), cap)
        if not raw:
            limits.add("addition_unverified")
            continue
        sources[path] = raw
        remaining -= len(raw)
    if not sources:
        return _empty()
    key = (root, tuple((path, candidates[path], hashlib.sha256(raw).digest()) for path, raw in sources.items()))
    cached = _LAST
    if cached and cached[0] == key and len(sources) == len(candidates):
        return dict(cached[1]), *cached[2:]
    verified = set()
    try:
        listing = run(root, "--literal-pathspecs", "ls-tree", "-lz", base, "--", *sorted(candidates))
        for item in filter(None, listing.split("\0")):
            meta, path = item.split("\t", 1)
            mode, kind, oid, size = meta.split()
            if (path not in sources or mode == "120000" or kind != "blob"
                    or oid != candidates[path] or int(size) > min(262144, remaining)):
                limits.add("addition_unverified")
                continue
            remaining -= int(size)
            raw = sources[path]
            try:
                old, prev, previous_options, old_env, old_flags = _index(run(root, "cat-file", "blob", oid))
                new, current, options, new_env, new_flags = _index(raw.decode("utf-8-sig"))
            except (ValueError, SyntaxError, RecursionError):
                limits.add("addition_unverified")
                continue
            flags.update((cmd, key[1]) for key, cmd in new_flags.items() if cmd and key not in old_flags)
            scopes.extend(option_scope.added(path, old, new))
            for method in python_methods.additions(path, old, new):
                if len(methods) > 16:
                    break
                methods.append(method)
            for command in option_scope.command_additions(path, old, new):
                if len(commands) > 16:
                    break
                commands.append(command)
            prior_env.update(old_env)
            current_env.update(new_env)
            before.update(withdrawn.index(old))
            surviving.update(withdrawn.index(new))
            configs.update(config_growth.changes(previous_options, options))
            verified.add(path)
            module = path[:-3].removesuffix("/__init__").replace("/", ".")
            for name in old:
                if len(declarations) > 16:
                    break
                if name not in new:
                    declarations.append((path, old[name].lineno, name))
            prior = None
            for name, node in new.items():
                if name not in old and prior in old and isinstance(node, ast.ClassDef):
                    # Adjacency alone says nothing about the responsibility of a new class.
                    doc = (ast.get_docstring(node, clean=False) or "")[:4096]
                    if re.search(r"(?<!\w)" + re.escape(prior) + r"\s*\(", doc):
                        neighbors[module + "." + prior] = module + "." + name
                prior = name
            for name, keys in current.items():
                known = prev.get(name, set())
                if len(known) >= 2 and known < keys and len(keys - known) <= 4:
                    groups.append((known, sorted(keys - known)))
    except (ports.VcsError, OSError, ValueError):
        limits.add("addition_unverified")
    declaration_limit = len(declarations) > 16
    if declaration_limit:
        limits.add("declaration_budget")
        declarations.clear()
    scope_limit = len(scopes) > 16
    if scope_limit:
        limits.add("option_case_budget")
        scopes.clear()
    if len(neighbors) + len(groups) + len(configs) + len(flags) > 16:
        limits.add("addition_budget")
        return _empty()
    changes = removed_env = ()
    cacheable = not scope_limit and not declaration_limit
    if verified == candidates.keys():
        oversized = len(prior_env - current_env) > 16
        if not oversized:
            removed_env = tuple(sorted(prior_env - current_env))
        if len(before.keys() - surviving) <= 16:
            changes = tuple((digest, *before[digest]) for digest in sorted(before.keys() - surviving))
        if oversized or len(before.keys() - surviving) > 16:
            limits.add("withdrawn_budget")
            cacheable = False
    else:
        limits.add("addition_unverified")
        cacheable = False
    if len(commands) > 16:
        limits.add("command_option_budget")
        commands.clear()
        cacheable = False
    if len(methods) > 16:
        limits.add("signature_budget")
        methods.clear()
        cacheable = False
    result = (tuple(sorted(configs)), changes, removed_env, tuple(sorted(flags)), tuple(declarations), tuple(methods), tuple(scopes),
              tuple(commands))
    if cacheable:
        # Publish one immutable snapshot. Concurrent queries can only evict it.
        frozen = tuple((frozenset(old), tuple(new)) for old, new in groups)
        _LAST = (key, tuple(neighbors.items()), frozen, *result)
    return neighbors, groups, *result


def unsupported_features(extras):
    """A new install option can invalidate a nearby negative support statement."""
    for term, added in extras.items():
        feature = term.partition("[")[2][:-1]
        if not added or len(feature) < 3:
            continue
        word = r"(?<![a-zA-Z0-9_-])" + re.escape(feature) + r"(?![a-zA-Z0-9_-])"
        yield term, re.compile(
            word + r"(?:\s+[a-z]+){0,2}\s+(?:is|are)\s+(?:not (?:yet )?supported|unsupported)\b"
            r"|\b(?:(?:does|do) not support|no support for)\s+" + word
            + r"|(?:暂不支持|尚未支持|不支持)\s*" + word
            + r"|" + word + r"\s*(?:暂不支持|尚未支持|不受支持)", re.I)


def evidence(facts, public, neighbors, groups, extras):
    """Return an existing reading location, never a position to write blindly."""
    mentions, headings, installs, ignored = {}, {}, {}, set()
    terms_of_interest = set(extras)
    for known, added in groups:
        terms_of_interest.update(known, added)
    for f in facts:
        path, line, d = f["file"], f["line"], f["detail"]
        if path not in public:
            continue
        if f["kind"] == "doc.mention" and d["name"] in terms_of_interest:
            mentions.setdefault((path, line), set()).add(d["name"])
        elif f["kind"] == "doc.unit" and d["type"] == "heading":
            if d.get("section_role") in ("history", "example"):
                ignored.add((path, d["section"]))
            elif neighbors and (m := _API.fullmatch(d["title"])):
                headings[path, m[1]] = line
    for (path, title), line in headings.items():
        if title in neighbors and (path, neighbors[title]) not in headings:
            yield path, line, neighbors[title], "api_neighbor"
    if not mentions:
        return
    for f in facts:
        path, line, d = f["file"], f["line"], f["detail"]
        if (path not in public or f["kind"] != "doc.unit" or (path, d["section"]) in ignored
                or not (groups and d["type"] == "paragraph" or extras and "package" in d)):
            continue
        terms = set()
        for n in range(line, d["end"] + 1):
            terms.update(mentions.get((path, n), ()))
        if "package" in d and extras:
            section = installs.setdefault((path, d["section"]), {})
            for term in terms:
                if term in extras:
                    section[term] = line
        elif len(terms) >= 2:
            for known, added in groups:
                if len(known & terms) >= 2:
                    for key in added:
                        if key not in terms:
                            yield path, line, key, "registry_peers"
    for (path, _), section in installs.items():
        earlier = {line for term, line in section.items() if not extras[term]}
        if len(earlier) >= 2:
            for term, added in extras.items():
                if added and term not in section:
                    yield path, max(earlier), term, "optional_group"
