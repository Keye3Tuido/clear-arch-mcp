"""Preview and apply a single knowledge document edit through the existing project ports."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path

from cleararch.domain import documents, organization

from . import ServiceError, configstore, doc_relations, ports, preflight, project
from .checks import build_graph
from .documents import bind_link

_MAX_BYTES = 4 * 1024 * 1024


def _export_closure(name, facts, inventory, adapter):
    edges = defaultdict(list)
    verified, opaque = set(), {}
    for f in facts:
        if f["kind"] == "doc.link":
            edges[f["file"]].append(f["detail"])
        elif f["kind"] == "doc.file":
            verified.add(f["file"])
        elif f["kind"] == "doc.unit" and f["detail"]["type"] in {"metadata", "opaque"}:
            opaque.setdefault(f["file"], f["line"])
    pending, included = [name], {name}
    for source in pending:
        if source in opaque or (adapter.handles(source) and source not in verified):
            raise ValueError(f"cannot guarantee a complete export of {source}:{opaque.get(source, 1)}; "
                             "the document or its resource references could not be verified")
        for link in edges.get(source, ()):
            raw = link["raw"]
            if (raw.startswith(("/", "\\")) and not raw.startswith("//") or raw.lower().startswith("file:")
                    or raw[1:3] in (":/", ":\\")):
                raise ValueError(f"cannot guarantee a complete export of {source}: non-relative resource {raw}")
            if link["status"] == "external":
                continue
            p = link.get("target")
            if (link["status"] != "resolved" or p not in inventory or
                    any(part.startswith(".") for part in Path(p).parts)):
                raise ValueError(f"cannot guarantee a complete export of {source}: {link['raw']}")
            if p not in included:
                if len(included) >= 512:
                    raise ValueError("more than 512 reachable files; use a separate checkout")
                included.add(p)
                pending.append(p)
    return sorted(included)


def _verify_relations(name, facts, new):
    """A nearby edit can invalidate a reviewed premise without touching its line."""
    bound = set()
    for f in facts:
        if f["kind"] != "doc.relation" or f["detail"]["status"] != "confirmed":
            continue
        if f["file"] == name:
            bound.add(f["line"])
        if f["detail"]["target"] == name:
            bound.add(f["detail"]["target_line"])
    if not bound:
        return
    positions = defaultdict(list)
    for f in new:
        if f["kind"] == "doc.unit":
            positions[f["detail"]["hash"]].append(f["line"])
    for f in facts:
        if f["file"] == name and f["line"] in bound and f["kind"] == "doc.unit":
            matches = positions[f["detail"]["hash"]]
            if f["line"] not in matches and len(matches) != 1:
                raise ValueError(f"plan would invalidate a semantic relation at {name}:{f['line']}; "
                                 "narrow the edit to independent sections")


def _destination(root, output_dir):
    if not output_dir:
        return None
    path = Path(output_dir)
    if (not path.is_absolute() or not path.parent.is_dir() or path.resolve() != path or path.is_relative_to(root)
            or path.exists() or path.is_symlink()):
        raise ValueError("use a new absolute output directory outside the project with an existing parent")
    return path


def _post_image(root, name, body, facts, inventory, graph, changes, adapter):
    """Reparse just the edited file, rebinding new links against the same source inventory."""
    fragment = ports.plugins().document_preview(root, name, body)
    if fragment.notes or not any(f["kind"] == "doc.file" for f in fragment.facts):
        raise ValueError("cannot verify proposed document")
    combined = [f for f in facts if f["file"] != name] + fragment.facts
    index = documents.Index(combined, inventory, graph.symbols, is_document=adapter.handles,
                            is_source=graph.files.__contains__)
    endpoints = doc_relations.Endpoints(root, graph, code_only=True)
    for f in fragment.facts:
        if f["kind"] == "doc.link":
            bind_link(index, f, endpoints)
    organization.verify([f for f in facts if f["file"] == name], fragment.facts, changes)
    _verify_relations(name, facts, fragment.facts)
    return combined


def _canonical(root, graph, digests, name, target):
    if (not target or target == name or target not in digests
            or any(part.startswith(".") for part in Path(target).parts)):
        raise ValueError("select another indexed non-hidden canonical document")
    dependencies = defaultdict(list)
    for dep in graph.deps:
        dependencies[dep.src].append(dep.dst)
    pending, seen = [target], set()
    while pending:
        node = pending.pop()
        if node == name:
            raise ValueError("canonical document already depends on this file; avoid a cycle")
        if node not in seen:
            seen.add(node)
            pending.extend(dependencies[node])
    data = ports.storage().source(root, Path(target), _MAX_BYTES)
    if len(data) > _MAX_BYTES or hashlib.sha256(data).hexdigest() != digests[target]:
        raise ValueError("canonical document is unavailable or changed")
    return data


def _plan(root, name, actions, start, end, destination, token, order, moves, canonical):
    cfg = configstore.load(root)
    graph, _ = build_graph(root, cfg, None)
    if any(note["file"] == doc_relations.JOURNAL.as_posix() for note in graph.notes):
        raise ValueError("cannot verify existing semantic relations; check the decision journal before editing")
    facts = [f for f in graph.facts if f["kind"].startswith("doc.")]
    digests = {f["file"]: f["detail"]["hash"] for f in facts if f["kind"] == "doc.file"}
    if name not in digests or any(part.startswith(".") for part in Path(name).parts):
        raise ValueError("select one indexed, readable, non-hidden document")
    storage = ports.current().documents
    path = Path(name)
    raw = ports.storage().source(root, path, _MAX_BYTES)
    if len(raw) > _MAX_BYTES or hashlib.sha256(raw).hexdigest() != digests[name]:
        raise ValueError("source is unavailable, larger than 4 MiB or changed; preserve the original")
    if "centralize" in actions or canonical:
        if actions != {"centralize"} or moves or order or end not in (None, start):
            raise ValueError("request centralize alone with one start_line and canonical path")
        kept = _canonical(root, graph, digests, name, canonical)
        updated, changes = organization.centralize(name, raw, facts, start, canonical, kept)
        if changes:
            permission = preflight.resolved_dependency(root, cfg, name, canonical)
            if not permission["allowed"]:
                raise ValueError(f"{permission.get('rule') or 'dependency'}: {permission['reason']}")
    else:
        updated, changes = organization.propose(name, raw, facts, actions, start, end, order, moves)
    inventory = set(ports.inventory(root))
    if moves and any(target not in inventory for target in moves.values()):
        raise ValueError("a replacement target is missing from the project inventory")
    adapter = ports.plugins().discover(root=root)["arch4docs"]
    if moves and any(adapter.handles(target) and target not in digests for target in moves.values()):
        raise ValueError("a replacement document could not be verified")
    if changes:
        facts = _post_image(root, name, updated, facts, inventory, graph, changes, adapter)
    targets = {e["target"] for e in changes if e["target"]}
    if destination:
        resources = _export_closure(name, facts, inventory, adapter)
    else:
        resources = sorted({name, *targets})
    expected = {p: digests[p] if p in digests else storage.document_digest(root, Path(p)) for p in resources}
    after = hashlib.sha256(updated).hexdigest()
    proof = [str(root), name, sorted(actions), start, end, order, moves, canonical, expected, after, changes,
             str(destination or "")]
    signature = hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
    report = {"file": name, "before": digests[name], "after": after, "changes": changes,
              "output_dir": str(destination or ""), "resources": resources,
              "status": "preview" if changes or destination else "unchanged"}
    if not token:
        if changes or destination:
            report["apply_token"] = signature
        return report
    if token != signature:
        raise ValueError("stale or mismatched plan; inspect a fresh preview before applying")
    if destination:
        storage.export_documents(root, destination, expected, name, updated)
        report["status"] = "exported"
    elif changes:
        for other in targets:
            if storage.document_digest(root, Path(other)) != expected[other]:
                raise ValueError(f"target changed during review: {other}")
        storage.replace_document(root, path, digests[name], updated)
        report["status"] = "applied"
    return report


def organize(project_root, path, *, actions=("deduplicate", "link"), start_line=1, end_line=None,
             output_dir="", apply_token="", section_order=(), moves=None, canonical=""):
    """Preview by default. Tokens identify exact bytes, choices and destination, not user authority."""
    if (not actions or not set(actions).issubset(organization.ACTIONS) or start_line < 1
            or (end_line is not None and end_line < start_line)):
        raise ServiceError("select valid actions and a non-empty line range")
    root, _ = project.prepare(project_root)
    try:
        name = project.relative(root, project.inputs(project_root, root, [path])[0])
        if Path(path).is_absolute() or ".." in Path(path).parts or (root / path).is_symlink():
            raise ValueError("use a project-relative document path, not a link")
        destination = _destination(root, output_dir)
        with project.config_lock(root), ports.file_snapshot():
            return _plan(root, name, set(actions), start_line, end_line, destination, apply_token, section_order,
                         moves, canonical)
    except (OSError, ValueError, RuntimeError, ports.PluginError) as exc:
        raise ServiceError(str(exc)) from exc
