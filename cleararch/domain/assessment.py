"""Rule-by-rule assessment of every rule in the rules document. Pure: all inputs are given.

Each rule gets one of three treatments:

- ``auto``: decided from source structure, with a pass/fail result and evidence;
- ``measure``: no single right answer, so the relevant metrics and features are reported
  (status ``info``, or ``warn`` when a threshold is crossed) and summarised in the ADR;
- ``semantic``: needs judgement about meaning; the result is a targeted question for the
  agent (status ``review``) together with whatever structural evidence exists.

Statuses: pass, fail, warn, info, review, n/a.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from . import changes, doc_review
from .assessment_report import (
    ADR_BYTES as ADR_BYTES, ADR_DECISIONS as ADR_DECISIONS, ADR_WINDOW as ADR_WINDOW,
    adr as adr, overview as overview,
)
from .config import UNCLASSIFIED, AssessmentPolicy
from .model import AssessmentGraph, ComponentMetrics, DependencyGraph, Violation

INNER = ("entities", "usecases")
TECH_WORDS = {"sql", "http", "https", "redis", "json", "xml", "db", "orm", "rest", "grpc", "kafka", "mysql",
              "postgres", "postgresql", "sqlite", "mongo", "mongodb", "cocos", "opengl", "vulkan", "qt", "react",
              "express", "spring", "django", "flask", "aws", "s3", "socket", "tcp", "udp", "android", "ios",
              "jdbc", "hibernate", "typeorm", "prisma", "graphql", "websocket"}
TECHNICAL_DIRS = {"controllers", "controller", "models", "model", "views", "view", "utils", "util", "helpers",
                  "helper", "common", "lib", "libs", "src", "core", "base", "misc", "shared", "services",
                  "service", "managers", "manager", "handlers", "components", "include", "app", "main"}
VIEWISH = {"view", "views", "ui", "gui", "screen", "screens", "page", "pages", "widget", "widgets", "driver",
           "drivers", "hal", "listener", "listeners", "presenter", "presenters"}
TEST_SUPPORT = re.compile(r"(^|/)(testing|testutils?|test_?api|test_?support|mocks?|fakes?|stubs?|fixtures?)(/|\.|_|$)",
                          re.I)
HW_HEADER = re.compile(r"^(stm32\w*|avr/|esp_|driver/|hardware/|arduino\.h|mbed\.h|cmsis\w*|nrf\w*|pico/|"
                       r"freertos/|xc\.h|msp430|ti/|fsl_|lpc\w+|samd\w*|registers?\.h|io\.h$)", re.I)
OS_HEADER = re.compile(r"^(windows\.h|unistd\.h|pthread\.h|sys/|freertos\.h|task\.h|queue\.h|semphr\.h|"
                       r"cmsis_os\w*|zephyr/|dispatch/|dlfcn\.h|fcntl\.h|signal\.h|winsock\w*|mach/|linux/)", re.I)
PLATFORM_NAMES = {"hal", "osal", "bsp", "platform", "platforms", "port", "ports", "drivers", "driver", "board",
                  "arch", "os"}


@dataclass
class Inputs:
    cfg: AssessmentPolicy            # strict configuration (as the standard uses it)
    graph: AssessmentGraph           # production code
    found: list[Violation]            # violations of a full strict evaluation
    metrics: dict[str, ComponentMetrics]
    summary: dict
    test_graph: DependencyGraph | None = None   # test code (tests are not part of the production graph)
    changed: set[str] | None = None   # files in scope of this check (None: whole project)
    modified: set[str] = field(default_factory=set)   # changed files that existed before (not added)
    co_change: list[changes.Pair] = field(default_factory=list)  # file a, file b, commits, ratio
    change_rate: dict[str, int] = field(default_factory=dict)  # component -> commits in the window
    window_days: int = 90
    history_available: bool = True
    build_links: list[dict] = field(default_factory=list)  # {"from", "to", "file", "line"} (source dirs)
    build_targets: int = 0
    root_files: set[str] = field(default_factory=set)
    history: dict = field(default_factory=dict)  # {"saved": [...], "changes": [...]} (MET-07)
    debt: int = 0
    exceptions: int = 0
    expired_exceptions: int = 0
    deploy_units: list[str] = field(default_factory=list)  # directories with their own build/deploy file
    test_error: str = ""


@dataclass(frozen=True)
class Evidence:
    """Exact sources, independent of presentation and preview limits."""
    lines: list[str]
    files: frozenset[str]
    components: frozenset[str]
    pairs: tuple[changes.Pair, ...]


@dataclass(frozen=True)
class Evaluation:
    rules: list[dict]
    evidence: dict[str, Evidence]
    coupling: changes.Coupling


class _Ctx:
    def __init__(self, i: Inputs):
        self.i = i
        self.cfg = i.cfg
        self.comp = {f: i.cfg.component_of(f) for f in i.graph.files}
        self.docs = {f["file"] for f in i.graph.facts if f["kind"] == "doc.file"}
        self.evidence: dict[str, Evidence] = {}
        self.coupling = changes.coupling(i.cfg, i.graph, i.co_change)
        self.paths = changes.dependency_paths(self.coupling)
        self.by_name: dict[str, list] = {}
        for s in i.graph.symbols:
            self.by_name.setdefault(s.name, []).append(s)
        self.found: dict[str, list[Violation]] = {}
        for v in i.found:
            self.found.setdefault(v.rule, []).append(v)

    def rule(self, id_: str, kind: str, status: str, summary: str, evidence: list[str] | None = None,
             ask: str | None = None, metrics: dict | None = None,
             *, files=(), components=(), pairs=()) -> dict:
        sources = set(files)
        for a, b, _, _ in pairs:
            sources.update((a, b))
            sources.update(self.paths.get((a, b), ()))
            sources.update(self.paths.get((b, a), ()))
        self.evidence[id_] = Evidence(evidence or [], frozenset(sources), frozenset(components), tuple(pairs))
        out: dict = {"id": id_, "kind": kind, "status": status, "summary": summary or "ok"}
        if evidence:
            out["evidence"] = evidence if status in ("fail", "warn") else evidence[:10]
            if len(evidence) > 10:
                out["evidence_total"] = len(evidence)
        if ask:
            out["ask"] = ask
        if metrics is not None:
            out["metrics"] = metrics
        return out

    def connection(self, pair: changes.Pair) -> str:
        a, b, _, _ = pair
        paths = [self.paths[key] for key in ((a, b), (b, a)) if key in self.paths]
        if not paths:
            return "history only"
        return "direct" if any(len(p) == 2 for p in paths) else "indirect"

    def pair_evidence(self, pair: changes.Pair) -> str:
        a, b, n, ratio = pair
        paths = [" -> ".join(self.paths[key]) for key in ((a, b), (b, a)) if key in self.paths]
        current = ", ".join(paths) or "no direct dependency detected or indirect path found"
        return f"{a} + {b}: {n} commits together ({ratio:.0%}). Current graph: {self.connection(pair)} ({current})."

    def layer(self, f: str) -> str | None:
        c = self.comp.get(f) or self.cfg.component_of(f)
        return c.layer if c else None

    def rank(self, layer: str | None) -> int | None:
        if not layer or layer == UNCLASSIFIED or layer not in self.cfg.layers:
            return None
        return self.cfg.layer_rank(layer)

    def inner(self, f: str) -> bool:
        return self.layer(f) in INNER

    def in_scope(self, f: str) -> bool:
        return True  # standing facts are project-wide; only change-specific prompts use i.changed

    def comp_name(self, f: str) -> str:
        c = self.comp.get(f) or self.cfg.component_of(f)
        return c.name if c else ""

    def last(self, path: str) -> str:
        return PurePosixPath(path).name.lower()


def _from_found(ctx: _Ctx, rule: str, kind: str, ok: str, bad: str, warn: bool = False) -> dict:
    vs = ctx.found.get(rule, [])
    if not vs:
        return ctx.rule(rule, kind, "pass", ok)
    ev = [f"{v.file}:{v.line} {v.message}. {v.fix}" for v in vs]
    return ctx.rule(rule, kind, "warn" if warn else "fail", bad.format(n=len(vs)), ev,
                    files=(f for v in vs for f in (v.file, *v.files) if f),
                    components=(v.component for v in vs if v.component))


# ---------------------------------------------------------------- dependency and boundary rules

def _dep05(ctx: _Ctx) -> dict:
    """Forbidden libraries, open() and environment reads block; other file access is reported."""
    r = _from_found(ctx, "DEP-05", "auto", "inner layers use no forbidden libraries", "{n} forbidden library uses")
    accesses = [f for f in ctx.i.graph.facts if f["kind"] == "file_io"
                and ctx.inner(f["file"]) and not ctx.cfg.is_test(f["file"])]
    ev = [f"{f['file']}:{f['line']} file access {f['detail']}" for f in accesses]
    if ev:
        summary = f"{len(ev)} file reads or writes in inner layers"
        if r["status"] == "fail":
            summary = f"{r['summary']} and {summary} for review"
            ev = [*r["evidence"], *("review: " + item for item in ev)]
        return ctx.rule("DEP-05", "auto", "fail" if r["status"] == "fail" else "warn", summary, ev,
                        files={v.file for v in ctx.found.get("DEP-05", ())} | {f["file"] for f in accesses},
                        ask="For each listed call: should this file access move behind an interface implemented in an "
                            "adapter? Keep it only if the file is part of what this layer is for.")
    return r


def _dep03(ctx: _Ctx) -> dict:
    code = [v for v in ctx.found.get("DEP-01", []) if v.file not in ctx.docs and v.subject not in ctx.docs]
    outward = len(code)
    inner_abs = [s for s in ctx.i.graph.symbols if s.abstract and ctx.inner(s.file)]
    implemented = {u.dst for u in ctx.i.graph.uses if u.kind == "extends" and u.dst and ctx.inner(u.dst)
                   and not ctx.inner(u.src)}
    m = {"outward_dependencies": outward, "inner_abstractions": len(inner_abs),
         "inner_abstractions_implemented_outside": len({s.file for s in inner_abs} & implemented)}
    if outward:
        return ctx.rule("DEP-03", "auto", "fail", f"{outward} outward dependencies are not inverted through interfaces",
                        [f"{v.file}:{v.line} -> {v.subject}" for v in code], metrics=m)
    return ctx.rule("DEP-03", "auto", "pass", "no outward dependency; control flow outward goes through inner interfaces",
                    metrics=m)


def _dep06(ctx: _Ctx) -> dict:
    concrete = []
    files: set[str] = set()
    total = 0
    for d in ctx.i.graph.deps:
        if d.src in ctx.docs or d.dst in ctx.docs or not ctx.inner(d.src) or not ctx.in_scope(d.src):
            continue
        a, b = ctx.comp_name(d.src), ctx.comp_name(d.dst)
        if not b or a == b:
            continue
        total += 1
        syms = [s for s in ctx.i.graph.symbols if s.file == d.dst]
        if syms and not any(s.abstract for s in syms) and ctx.layer(d.dst) != "entities":
            files.update((d.src, d.dst))
            concrete.append(f"{d.src}:{d.line} -> {d.dst} (only concrete types)")
    m = {"cross_component_dependencies_from_inner_layers": total, "on_concrete_only": len(concrete)}
    if concrete:
        return ctx.rule("DEP-06", "measure", "warn", f"{len(concrete)} inner-layer dependencies point at files with only "
                        "concrete types (entities excluded)", concrete, metrics=m, files=files)
    return ctx.rule("DEP-06", "measure", "info", "inner layers depend on abstractions or entities", metrics=m)


def _dep07(ctx: _Ctx) -> dict:
    bad, entity_out = [], []
    files: set[str] = set()
    deps_of: dict[str, set[str]] = {}
    for d in ctx.i.graph.deps:
        deps_of.setdefault(d.src, set()).add(d.dst)
    for fct in ctx.i.graph.facts:
        if fct["kind"] != "signature" or not ctx.in_scope(fct["file"]):
            continue
        src_rank = ctx.rank(ctx.layer(fct["file"]))
        if src_rank is None:
            continue
        visible = deps_of.get(fct["file"], set()) | {fct["file"]}
        for t in (fct.get("detail") or {}).get("types", []):
            for s in [x for x in ctx.by_name.get(t.split(".")[-1], []) if x.file in visible]:
                r = ctx.rank(ctx.layer(s.file))
                if r is not None and r > src_rank:
                    files.update((fct["file"], s.file))
                    bad.append(f"{fct['file']}:{fct['line']} {fct['detail']['name']} uses {t} from "
                               f"{ctx.layer(s.file)} ({s.file})")
                elif ctx.layer(fct["file"]) == "usecases" and ctx.layer(s.file) == "entities" and not s.abstract:
                    files.update((fct["file"], s.file))
                    entity_out.append(f"{fct['file']}:{fct['line']} {fct['detail']['name']} passes entity {t}")
    ask = ("For each listed use-case function: does the entity cross the boundary to an "
           "adapter? If so, return a plain request/response structure instead.")
    if bad:
        return ctx.rule("DEP-07", "auto", "fail", f"{len(bad)} signatures in inner layers use types from outer layers",
                        [*bad, *("review: " + item for item in entity_out)], ask=ask if entity_out else None, files=files)
    if entity_out:
        return ctx.rule("DEP-07", "semantic", "review", f"{len(entity_out)} use-case signatures pass entity objects",
                        entity_out, ask=ask, files=files)
    return ctx.rule("DEP-07", "auto", "pass", "no signature in an inner layer uses an outer-layer type")


def _dep09(ctx: _Ctx) -> dict:
    ev = []
    for d in ctx.i.graph.deps:
        if ctx.layer(d.src) == "adapters" and ctx.layer(d.dst) == "frameworks" and ctx.in_scope(d.src):
            ev.append(f"{d.src}:{d.line} -> {d.dst}")
    if ev:
        return ctx.rule("DEP-09", "auto", "fail", f"{len(ev)} adapter dependencies go to frameworks directly "
                        "(dependencies must point inward; adapters should not reach infrastructure)", ev)
    return ctx.rule("DEP-09", "auto", "pass", "adapters do not depend on frameworks implementations")


def _dep11(ctx: _Ctx) -> dict:
    sw = ctx.found.get("CLS-02", []) + ctx.found.get("EMB-03", [])
    ev = [f"{v.file}:{v.line} {v.message}" for v in sw]
    return ctx.rule("DEP-11", "semantic", "review", f"{len(ev)} type or platform switches found in inner layers", ev,
                    files=(v.file for v in sw),
                    ask="Did this change add the same conditional (type, platform, feature flag) in several places? "
                        "If so, put the varying behaviour behind one polymorphic extension point.")


# ---------------------------------------------------------------- component rules

def _cmp01(ctx: _Ctx) -> dict:
    big = []
    files = []
    per_file: dict[str, list] = {}
    for s in ctx.i.graph.symbols:
        per_file.setdefault(s.file, []).append(s)
    for f, syms in sorted(per_file.items()):
        if ctx.in_scope(f):
            methods = sum(s.methods for s in syms)
            if len(syms) >= 4 or methods >= 25:
                files.append(f)
                big.append(f"{f}: {len(syms)} types, {methods} methods")
    scope = sorted((ctx.i.changed or set()).intersection(ctx.i.graph.files))
    return ctx.rule("CMP-01", "semantic", "review", f"{len(big)} files with many types or methods in scope", big,
                    files=files,
                    ask="For each changed module: list the groups of people (actors) whose requests it serves. If more "
                        "than one, split the logic by actor. Start with: " + ", ".join((files or scope)[:5]))


def _cmp02(ctx: _Ctx) -> dict:
    cross = ctx.coupling.cross
    same = len(ctx.coupling.pairs) - len(cross)
    connections = [ctx.connection(p) for p in cross]
    direct, indirect = connections.count("direct"), connections.count("indirect")
    historical = connections.count("history only")
    m = {"window_days": ctx.i.window_days, "co_changing_pairs": len(ctx.coupling.pairs),
         "cross_pairs_with_direct_dependency": direct,
         "cross_pairs_with_indirect_dependency": indirect, "cross_pairs_without_path": historical,
         "pairs_across_components": len(cross), "pairs_within_components": same}
    ev = [ctx.pair_evidence(pair) for pair in cross]
    if not ctx.coupling.pairs:
        return ctx.rule("CMP-02", "measure", "info", "not enough commit history to measure change coupling", metrics=m)
    status = "warn" if cross and len(cross) > same else "info"
    return ctx.rule("CMP-02", "measure", status, f"{len(cross)} of {len(ctx.coupling.pairs)} frequently co-changing file "
                    f"pairs cross component boundaries ({direct} direct, {indirect} indirect, "
                    f"{historical} without a detected path)", ev, metrics=m,
                    pairs=cross)


def _cmp03(ctx: _Ctx) -> dict:
    abstracts = [s for s in ctx.i.graph.symbols if s.abstract]
    interfaces = [s for s in abstracts if s.methods >= 8]
    wide = [f"{s.file}:{s.line} {s.name}: {s.methods} methods" for s in interfaces]
    m = {"interfaces": len(abstracts), "max_methods": max((s.methods for s in abstracts), default=0),
         "wide_interfaces": len(wide)}
    if wide:
        return ctx.rule("CMP-03", "measure", "warn", f"{len(wide)} interfaces have 8 or more methods", wide, metrics=m,
                        files=(s.file for s in interfaces),
                        ask="For each wide interface: do all callers use all its methods? Split it per caller if not.")
    return ctx.rule("CMP-03", "measure", "info", "no interface has 8 or more methods", metrics=m)


def _cmp04(ctx: _Ctx) -> dict:
    marks = sorted(f for f in ctx.i.root_files if re.match(
        r"(version|changelog|changes|history|news|release|package\.json|pyproject\.toml|setup\.py|pom\.xml|"
        r"build\.gradle|cargo\.toml|.*\.podspec|conanfile\.\w+|vcpkg\.json)", f, re.I))
    has_version = any(re.match(r"(version|package\.json|pyproject|setup\.py|pom|build\.gradle|cargo|conanfile|vcpkg)",
                               f, re.I) for f in marks)
    has_log = any(re.match(r"(changelog|changes|history|news|release)", f, re.I) for f in marks)
    m = {"version_file": has_version, "change_log": has_log, "found": marks}
    status = "info" if (has_version and has_log) else "warn"
    return ctx.rule("CMP-04", "measure", status, "release metadata: " + (", ".join(marks) or "none"), metrics=m,
                    ask=None if status == "info" else "If other projects reuse this code, add a version and a change log.")


def _cmp05(ctx: _Ctx) -> dict:
    sizes: dict[str, int] = {}
    for owner in ctx.coupling.owners.values():
        sizes[owner.name] = sizes.get(owner.name, 0) + 1
    cross = len(ctx.coupling.cross)
    m = {"components": len(ctx.cfg.components), "files_per_component": dict(sorted(sizes.items())),
         "cross_component_co_changes": cross, "co_changes": len(ctx.coupling.pairs)}
    leaning = ("toward CCP (split by change)" if cross <= len(ctx.coupling.pairs) / 2 else
               "changes often span components: consider grouping by change (CCP)")
    return ctx.rule("CMP-05", "measure", "info", f"{len(ctx.cfg.components)} components; {leaning}", metrics=m)


def _cmp06(ctx: _Ctx) -> dict:
    return ctx.rule("CMP-06", "semantic", "review", "duplication needs a judgement about why code changes",
                    ask="Did this change merge or reuse similar code from two places? State whether both places always "
                        "change for the same reason at the same rate; keep them separate if not.")


# ---------------------------------------------------------------- metrics rules

def _met02(ctx: _Ctx) -> dict:
    rows, off = {}, []
    components = set()
    for c in ctx.cfg.components:
        m = ctx.i.metrics.get(c.name)
        if not m or m.instability is None or m.abstractness is None:
            continue
        rows[c.name] = {"layer": c.layer, "I": m.instability, "A": m.abstractness, "D": m.distance}
        if c.layer in ("frameworks", "main") and m.abstractness > 0.5:
            components.add(c.name)
            off.append(f"{c.name} ({c.layer}) is abstract (A={m.abstractness:.2f}); outer layers should be concrete")
    return ctx.rule("MET-02", "measure", "warn" if off else "info",
                    "stability and abstractness per component" + (f"; {len(off)} off the expected side" if off else ""),
                    off, metrics=rows, components=components)


def _met04(ctx: _Ctx) -> dict:
    s = ctx.i.summary or {}
    if s.get("mean") is None:
        return ctx.rule("MET-04", "measure", "info", "no component has both I and A", metrics=s)
    status = "warn" if s.get("outliers") or s["mean"] > ctx.cfg.d_max else "info"
    return ctx.rule("MET-04", "measure", status, f"D mean {s['mean']:.2f}, variance {s['variance']:.2f}"
                    + (f", outliers: {', '.join(s['outliers'])}" if s.get("outliers") else ""), metrics=s)


def _met07(ctx: _Ctx) -> dict:
    h = ctx.i.history
    if h.get("error"):
        return ctx.rule("MET-07", "measure", "warn", h["error"], metrics=h)
    if not h.get("saved"):
        return ctx.rule("MET-07", "measure", "info",
                        "no saved release metrics yet (saved automatically at tagged commits)",
                        metrics=h)
    if not h.get("compared_to"):
        return ctx.rule("MET-07", "measure", "info", "no earlier release for comparison", metrics=h)
    ch = h.get("changes") or []
    ev = [f"{c['component']}: D {c['previous']:.2f} -> {c['current']:.2f} since {c['since']}" for c in ch]
    return ctx.rule("MET-07", "measure", "warn" if ch else "info",
                    f"compared with {h['compared_to']}: {len(ch)} components rose by more than {ctx.cfg.d_jump}",
                    ev, metrics=h, components=(c["component"] for c in ch))


# ---------------------------------------------------------------- class rules

def _cls01(ctx: _Ctx) -> dict:
    mods = sorted(f for f in ctx.i.modified if f not in ctx.docs and f in ctx.i.graph.files and ctx.inner(f))
    if not mods:
        return ctx.rule("CLS-01", "semantic", "pass", "no existing inner-layer file was modified in scope")
    return ctx.rule("CLS-01", "semantic", "review", f"{len(mods)} existing inner-layer files were modified", mods,
                    files=mods,
                    ask="For each listed file: could the new behaviour have been added as a new implementation or plugin "
                        "instead of editing this file? Say why the edit was necessary.")


def _cls03(ctx: _Ctx) -> dict:
    tech = []
    files: set[str] = set()
    for s in ctx.i.graph.symbols:
        if s.abstract and ctx.inner(s.file):
            words = {w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", s.name)}
            hit = sorted(words & TECH_WORDS)
            if hit:
                files.add(s.file)
                tech.append(f"{s.file}:{s.line} {s.name} names a technology ({', '.join(hit)})")
    if tech:
        return ctx.rule("CLS-03", "auto", "fail", f"{len(tech)} inner-layer interfaces are named after technologies", tech,
                        files=files,
                        ask="Rename each to what the caller needs (for example OrderStore instead of SqlOrderRepo).")
    return ctx.rule("CLS-03", "semantic", "review", "no inner interface is named after a technology",
                    ask="Are new interfaces shaped by what their callers need, in domain words?")


def _cls04(ctx: _Ctx) -> dict:
    states = [f for f in ctx.i.graph.facts if f["kind"] == "mutable_state"
              and ctx.inner(f["file"]) and ctx.in_scope(f["file"])]
    ev = [f"{f['file']}:{f['line']} {f['detail']}" for f in states]
    if ev:
        return ctx.rule("CLS-04", "measure", "warn",
                        f"{len(ev)} module-level or static mutable variables in inner layers", ev,
                        files=(f["file"] for f in states),
                        ask="Can each be passed in or made immutable? If shared state is needed, keep it in one component.")
    return ctx.rule("CLS-04", "measure", "info", "no module-level or static mutable state in inner layers")


# ---------------------------------------------------------------- structure rules

def _str04(ctx: _Ctx) -> dict:
    missing = ctx.found.get("STR-04", [])
    if not missing:
        return ctx.rule("STR-04", "auto", "pass", "every source file belongs to a classified component")
    groups = {}
    for v in missing:
        key = v.component or str(PurePosixPath(v.file).parent)
        groups.setdefault((v.subject, key), []).append(v.file)
    lines = [f"{subject}: {name} ({len(paths)} files), e.g. {paths[0]}"
             for (subject, name), paths in sorted(groups.items())]
    return ctx.rule("STR-04", "auto", "fail",
                    f"{len(missing)} files need layout review in {len(groups)} groups", lines,
                    files=(v.file for v in missing), components=(v.component for v in missing if v.component))


def _str01(ctx: _Ctx) -> dict:
    roots = sorted({c.path.split("/")[-1] for c in ctx.cfg.components if c.path != "."})
    technical = [r for r in roots if r.lower() in TECHNICAL_DIRS or r.lower() in VIEWISH]
    ratio = len(technical) / len(roots) if roots else 0
    m = {"component_names": roots, "technical": technical, "technical_ratio": round(ratio, 2)}
    status = "warn" if ratio > 0.5 else "info"
    return ctx.rule("STR-01", "measure", status, f"{len(technical)} of {len(roots)} component names are technical rather "
                    "than business terms", technical if status == "warn" else None, metrics=m)


def _str02(ctx: _Ctx) -> dict:
    with_pub = [c.name for c in ctx.cfg.components if c.public]
    m = {"components_with_public_entry": with_pub, "components": len(ctx.cfg.components)}
    bypasses = ctx.found.get("DEP-08", [])
    if bypasses:
        return ctx.rule("STR-02", "auto", "fail", f"{len(bypasses)} references bypass a component's public entry",
                        [f"{v.file}:{v.line} -> {v.subject}" for v in bypasses], metrics=m)
    return ctx.rule("STR-02", "auto", "pass", f"{len(with_pub)} components declare a public entry; none is bypassed",
                    metrics=m)


def _str03(ctx: _Ctx) -> dict:
    if not ctx.i.build_targets:
        return ctx.rule("STR-03", "measure", "info", "no build targets found; boundaries are not enforced by the build",
                        metrics={"targets": 0})
    bad = []
    for l in ctx.i.build_links:
        a, b = ctx.rank(ctx.layer(l["from"] + "/x")), ctx.rank(ctx.layer(l["to"] + "/x"))
        if a is not None and b is not None and a < b:
            bad.append(f"{l['file']}:{l['line']} target in {l['from']} links {l['to']}")
    m = {"targets": ctx.i.build_targets, "links": len(ctx.i.build_links)}
    if bad:
        return ctx.rule("STR-03", "auto", "fail", f"{len(bad)} build links go from inner to outer layers", bad, metrics=m)
    return ctx.rule("STR-03", "auto", "pass", f"{ctx.i.build_targets} build targets; no link points outward", metrics=m)


# ---------------------------------------------------------------- boundary rules

def _branches(ctx: _Ctx) -> dict[str, int]:
    return {f["file"]: int(f["detail"] or 0) for f in ctx.i.graph.facts if f["kind"] == "branches"}


def _bnd01(ctx: _Ctx) -> dict:
    br = _branches(ctx)
    ev = []
    files: set[str] = set()
    for f, n in sorted(br.items()):
        c = ctx.comp.get(f)
        parts = {p.lower() for p in PurePosixPath(f).parts[:-1]}
        if c and (parts & VIEWISH) and n >= 10 and ctx.in_scope(f):
            files.add(f)
            ev.append(f"{f}: {n} branches")
    if ev:
        return ctx.rule("BND-01", "measure", "warn", f"{len(ev)} view or driver files contain 10 or more branches", ev,
                        files=files,
                        ask="Move decisions from these files into a presenter, gateway or use case so the humble part "
                            "only moves data.")
    return ctx.rule("BND-01", "measure", "info", "view and driver files are thin")


def _bnd02(ctx: _Ctx) -> dict:
    pres = [c.name for c in ctx.cfg.components if {"presenter", "presenters", "viewmodel", "viewmodels"} &
            set(c.path.lower().split("/"))]
    return ctx.rule("BND-02", "semantic", "review", f"{len(pres)} presenter components", metrics={"presenters": pres},
                    ask="Do views receive ready-to-show values (strings, flags, numbers) from a presenter, without "
                        "formatting or deciding themselves?")


def _bnd03(ctx: _Ctx) -> dict:
    ev = [f"{f['file']}:{f['line']} {f['detail']}" for f in ctx.i.graph.facts
          if f["kind"] == "sql" and ctx.inner(f["file"])]
    if ev:
        return ctx.rule("BND-03", "auto", "fail", f"{len(ev)} SQL statements in inner layers", ev)
    return ctx.rule("BND-03", "auto", "pass", "no SQL text in inner layers (ORM libraries are checked by DEP-05)")


def _bnd04(ctx: _Ctx) -> dict:
    br = _branches(ctx)
    mains = [f for f in ctx.i.graph.files if ctx.layer(f) == "main"]
    types = sum(1 for s in ctx.i.graph.symbols if s.file in mains)
    branches = sum(br.get(f, 0) for f in mains)
    m = {"main_files": len(mains), "types": types, "branches": branches}
    if types > 5 or branches > 30:
        return ctx.rule("BND-04", "measure", "warn", f"main holds {types} types and {branches} branches", metrics=m,
                        ask="Is everything in main object creation, configuration and start-up? Move business logic inward.")
    return ctx.rule("BND-04", "measure", "info", f"main holds {types} types and {branches} branches", metrics=m)


def _bnd05(ctx: _Ctx) -> dict:
    impl: dict[str, set[str]] = {}
    for u in ctx.i.graph.uses:
        if u.kind == "extends" and u.dst:
            impl.setdefault(u.dst, set()).add(ctx.comp_name(u.src))
    partial = []
    files: set[str] = set()
    for s in ctx.i.graph.symbols:
        if s.abstract and s.file in impl and impl[s.file] == {ctx.comp_name(s.file)}:
            files.add(s.file)
            partial.append(f"{s.file}:{s.line} {s.name} is implemented only inside its own component")
    return ctx.rule("BND-05", "measure", "info", f"{len(partial)} partial boundaries (interface and its only "
                    "implementations in one component)", partial, files=files,
                    ask="Record in the ADR why each partial boundary is enough for now and when it becomes a full one."
                    if partial else None)


# ---------------------------------------------------------------- test rules

def _tests(ctx: _Ctx):
    graph = ctx.i.test_graph
    if graph is None:
        return frozenset(), ()
    code = graph.files.difference(ctx.docs)
    return code, [d for d in graph.deps if d.src in code and d.dst in ctx.coupling.owners and d.dst not in ctx.docs]


def _tst02(ctx: _Ctx) -> dict:
    if ctx.i.test_error:
        return ctx.rule("TST-02", "measure", "n/a", ctx.i.test_error)
    files, deps = _tests(ctx)
    direct = via_outer = 0
    for f in files:
        layers = {ctx.layer(d.dst) for d in deps if d.src == f}
        if layers & set(INNER) and not layers & {"adapters", "frameworks", "main"}:
            direct += 1
        elif layers & {"adapters", "frameworks", "main"}:
            via_outer += 1
    m = {"test_files": len(files), "test_only_inner_layers": direct, "tests_through_outer_layers": via_outer}
    if not files:
        return ctx.rule("TST-02", "measure", "warn", "no test files found", metrics=m)
    return ctx.rule("TST-02", "measure", "info", f"{direct} test files exercise inner layers directly, {via_outer} go "
                    "through outer layers", metrics=m,
                    ask="Do business-rule tests call use cases directly, without UI, database or framework?")


def _tst03(ctx: _Ctx) -> dict:
    if ctx.i.test_error:
        return ctx.rule("TST-03", "measure", "n/a", ctx.i.test_error)
    files, deps = _tests(ctx)
    internal, wide = [], []
    affected: set[str] = set()
    for f in files:
        targets = {d.dst for d in deps if d.src == f}
        if len(targets) >= 8:
            affected.add(f)
            wide.append(f"{f}: depends on {len(targets)} production files")
        for d in deps:
            c = ctx.cfg.component_of(d.dst) if d.src == f else None
            if c and c.public and not any(d.dst == p or d.dst.startswith(p.rstrip('/') + '/') for p in c.public):
                affected.update((f, d.dst))
                internal.append(f"{f}:{d.line} uses internal {d.dst}")
    m = {"tests_using_internals": len(internal), "tests_coupled_to_many_files": len(wide)}
    status = "warn" if internal or wide else "info"
    return ctx.rule("TST-03", "measure", status, f"{len(internal)} test references to component internals, "
                    f"{len(wide)} tests coupled to 8 or more production files", internal + wide, metrics=m, files=affected)


def _tst04(ctx: _Ctx) -> dict:
    ev = sorted(f for f in ctx.i.graph.files if f not in ctx.docs and TEST_SUPPORT.search(f) and ctx.comp.get(f))
    if ev:
        return ctx.rule("TST-04", "auto", "fail", f"{len(ev)} test-support files are inside production components", ev)
    return ctx.rule("TST-04", "auto", "pass", "no test-support code inside production components")


def _tst05(ctx: _Ctx) -> dict:
    platform = ctx.found.get("DEP-05", []) + ctx.found.get("EMB-03", [])
    files = {v.file for v in platform}
    ties = [f"{v.file}:{v.line} {v.subject}" for v in platform]
    if ctx.i.test_error:
        if ties:
            return ctx.rule("TST-05", "measure", "warn", f"{len(ties)} platform ties, test coverage unknown",
                            ties, files=files)
        return ctx.rule("TST-05", "measure", "n/a", ctx.i.test_error)
    _, deps = _tests(ctx)
    tested = {ctx.comp_name(d.dst) for d in deps if ctx.comp_name(d.dst)}
    doc_only = {ctx.comp_name(f) for f in ctx.docs} - {ctx.comp_name(f) for f in ctx.i.graph.files - ctx.docs}
    inner = [c.name for c in ctx.cfg.components if c.layer in INNER and c.name not in doc_only]
    untested = [c for c in inner if c not in tested]
    m = {"inner_components": inner, "without_tests": untested, "platform_ties_in_inner": len(platform)}
    status = "warn" if untested or platform else "info"
    return ctx.rule("TST-05", "measure", status, f"{len(untested)} inner components have no tests; {len(platform)} "
                    "platform ties in inner layers", untested + ties, metrics=m, files=files)


# ---------------------------------------------------------------- embedded rules

def _embedded(ctx: _Ctx) -> bool:
    if any(PurePosixPath(c.path).name.lower() in PLATFORM_NAMES for c in ctx.cfg.components):
        return True
    return any(HW_HEADER.match(e.name) for e in ctx.i.graph.external)


def _platform_file(ctx: _Ctx, f: str) -> bool:
    return bool({p.lower() for p in PurePosixPath(f).parts[:-1]} & PLATFORM_NAMES)


def _emb(ctx: _Ctx, rule: str, pattern, what: str) -> dict:
    if not _embedded(ctx):
        return ctx.rule(rule, "auto", "n/a", "no hardware or platform layer detected")
    ev = [f"{e.src}:{e.line} {e.name}" for e in ctx.i.graph.external
          if pattern.match(e.name) and not _platform_file(ctx, e.src) and ctx.in_scope(e.src)]
    if ev:
        return ctx.rule(rule, "auto", "fail", f"{len(ev)} {what} outside the platform layer", ev)
    return ctx.rule(rule, "auto", "pass", f"{what} only in the platform layer")


def _emb04(ctx: _Ctx) -> dict:
    if not _embedded(ctx):
        return ctx.rule("EMB-04", "auto", "n/a", "no hardware or platform layer detected")
    ev = [f"{f['file']}:{f['line']} {f['detail']}" for f in ctx.i.graph.facts
          if f["kind"] == "chip_extension" and not _platform_file(ctx, f["file"])]
    if ev:
        return ctx.rule("EMB-04", "auto", "fail", f"{len(ev)} chip-specific extensions outside the platform layer", ev)
    return ctx.rule("EMB-04", "auto", "pass", "no chip-specific extensions outside the platform layer")


# ---------------------------------------------------------------- decision rules

def _dec01(ctx: _Ctx) -> dict:
    m = {"baseline_debt": ctx.i.debt, "exceptions": ctx.i.exceptions, "expired_exceptions": ctx.i.expired_exceptions}
    status = "warn" if ctx.i.debt or ctx.i.expired_exceptions else "info"
    return ctx.rule("DEC-01", "measure", status, f"architecture debt: {ctx.i.debt} baselined problems, "
                    f"{ctx.i.exceptions} exceptions", metrics=m)


def _dec02(ctx: _Ctx) -> dict:
    by_layer: dict[str, set[str]] = {}
    for e in ctx.i.graph.external:
        layer = ctx.layer(e.src) or "?"
        top = e.name.split("/")[0].split(".")[0]
        by_layer.setdefault(layer, set()).add(top)
    m = {l: sorted(v)[:30] for l, v in sorted(by_layer.items())}
    inner_libs = sorted(set().union(*(by_layer.get(l, set()) for l in INNER)))
    return ctx.rule("DEC-02", "measure", "info", f"external libraries per layer; inner layers use {len(inner_libs)}",
                    metrics=m)


def _dec03(ctx: _Ctx) -> dict:
    rates = ctx.i.change_rate
    m: dict = {"commits_per_component": dict(sorted(rates.items())),
               "window_days": ctx.i.window_days, "history_available": ctx.i.history_available}
    if not ctx.i.history_available:
        return ctx.rule("DEC-03", "measure", "info", "change history unavailable", metrics=m)
    callers, links = changes.refactoring_evidence(ctx.coupling, ctx.docs)
    pain = {v.component for v in ctx.found.get("MET-05", [])}
    ranked = []
    for name, count in rates.items():
        metric = ctx.i.metrics.get(name)
        if not metric or count < 3 or name in ctx.cfg.stable_exempt:
            continue
        clients = len(callers.get(name, ()))
        if metric.fan_in and not clients and name not in links:
            m.setdefault("support_only", []).append(name)
            continue
        if name in pain or clients >= 3 or name in links:
            action = ("Isolate the changing contract behind a caller-owned interface." if name in pain else
                      "Review jointly changing responsibilities across components." if name in links else
                      "Separate frequently changed behaviour from the stable API.")
            noun = "caller" if clients == 1 else "callers"
            detail = f"{name}: {count} commits, {clients} non-tooling {noun}."
            if name in links:
                detail += f" {ctx.pair_evidence(links[name])}"
            ranked.append((name not in pain, -count * max(clients, 1), name, f"{detail} {action}"))
    ranked.sort()
    m["candidates"] = [r[2] for r in ranked]
    ev = [r[-1] for r in ranked]
    summary = (f"{len(ev)} refactoring candidates over {ctx.i.window_days} days" if ev else
               f"change rates over {ctx.i.window_days} days")
    return ctx.rule("DEC-03", "measure", "warn" if ev else "info", summary, ev, metrics=m,
                    components=m["candidates"], pairs=ctx.coupling.involving(set(m["candidates"])))


def _dec04(ctx: _Ctx) -> dict:
    impl: dict[str, int] = {}
    for u in ctx.i.graph.uses:
        if u.kind == "extends" and u.dst:
            impl[u.dst] = impl.get(u.dst, 0) + 1
    used = {d.dst for d in ctx.i.graph.deps}
    abstracts = [s for s in ctx.i.graph.symbols if s.abstract]
    unused = [f"{s.file}:{s.line} {s.name}" for s in abstracts if impl.get(s.file, 0) == 0 and s.file not in used]
    structural = [s for s in abstracts if impl.get(s.file, 0) == 0 and s.file in used]
    single = [f"{s.file}:{s.line} {s.name}" for s in abstracts if impl.get(s.file, 0) == 1]
    m = {"interfaces": len(abstracts), "unused": len(unused), "with_one_explicit_implementation": len(single),
         "used_without_explicit_implementation": len(structural)}
    return ctx.rule("DEC-04", "measure", "warn" if unused else "info",
                    f"{len(unused)} interfaces are neither implemented nor used; {len(single)} have one implementation; "
                    f"{len(structural)} are used but implemented structurally or not at all", unused + single, metrics=m,
                    files=(s.file for s in abstracts if impl.get(s.file, 0) == 1 or
                           (not impl.get(s.file) and s.file not in used)))


def _dec05(ctx: _Ctx) -> dict:
    m = {"deployable_units": ctx.i.deploy_units}
    return ctx.rule("DEC-05", "measure", "info", f"{len(ctx.i.deploy_units)} deployable units found", metrics=m)


def _dec06(ctx: _Ctx) -> dict:
    mode = "source-level (one deployable)" if len(ctx.i.deploy_units) <= 1 else "deployment-level or service-level"
    m = {"decoupling_mode": mode, "build_targets": ctx.i.build_targets, "components": len(ctx.cfg.components)}
    return ctx.rule("DEC-06", "measure", "info", f"decoupling mode: {mode}", metrics=m)


# ---------------------------------------------------------------- all rules

def relevant_questions(i: Inputs) -> set[str]:
    """Gate prompts without named evidence. Full reviews keep all questions."""
    changed = i.changed or set()
    files = changed.intersection(i.graph.files)
    active = set()
    if files:
        active.add("CMP-01")
    if len(files) >= 2:
        active.add("CMP-06")
    if any(s.abstract and s.file in files for s in i.graph.symbols):
        active.add("CLS-03")
    if any(f["file"] in files and f["kind"] == "branches" and int(f.get("detail") or 0) >= 2
           for f in i.graph.facts):
        active.add("DEP-11")
    if any(set(re.split(r"[/_.-]", f.lower())) & VIEWISH for f in files):
        active.add("BND-02")
    if any(c.layer in INNER for c in i.cfg.components) and any(i.cfg.is_test(f) for f in changed):
        active.add("TST-02")
    return active


def evaluate(i: Inputs) -> Evaluation:
    c = _Ctx(i)
    out = [
        _from_found(c, "DEP-01", "auto", "dependencies point inward", "{n} dependencies point outward"),
        _from_found(c, "DEP-02", "auto", "no dependency cycles", "{n} dependency cycles"),
        _dep03(c),
        _from_found(c, "DEP-04", "auto", "inner layers do not construct outer types", "{n} outer types constructed"),
        _dep05(c),
        _dep06(c), _dep07(c),
        _from_found(c, "DEP-08", "auto", "public entries are respected", "{n} references to component internals"),
        _dep09(c),
        _from_found(c, "DEP-10", "auto", "no framework base classes or annotations inside",
                    "{n} framework types in inner layers"),
        _dep11(c),
        _cmp01(c), _cmp02(c), _cmp03(c), _cmp04(c), _cmp05(c), _cmp06(c),
        _from_found(c, "MET-01", "auto", "dependencies point at more stable components",
                    "{n} dependencies point at less stable components", warn=True),
        _met02(c),
        _from_found(c, "MET-03", "auto", f"every component has D <= {i.cfg.d_max}", "{n} components above the D limit",
                    warn=True),
        _met04(c),
        _from_found(c, "MET-05", "auto", "no changing component in the zone of pain", "{n} components in the zone of pain",
                    warn=True),
        _from_found(c, "MET-06", "auto", "no component in the zone of uselessness",
                    "{n} components in the zone of uselessness", warn=True),
        _met07(c),
        _cls01(c),
        _from_found(c, "CLS-02", "auto", "no type switches in inner layers", "{n} type switches in inner layers",
                    warn=True),
        _cls03(c), _cls04(c),
        _str01(c), _str02(c), _str03(c),
        _str04(c),
        _bnd01(c), _bnd02(c), _bnd03(c), _bnd04(c), _bnd05(c),
        _from_found(c, "TST-01", "auto", "production code does not depend on tests", "{n} dependencies on test code"),
        _tst02(c), _tst03(c), _tst04(c), _tst05(c),
        _emb(c, "EMB-01", HW_HEADER, "hardware headers"),
        _emb(c, "EMB-02", OS_HEADER, "operating-system headers"),
        _from_found(c, "EMB-03", "auto", "no platform conditionals in inner layers",
                    "{n} platform conditionals in inner layers"),
        _emb04(c),
        _dec01(c), _dec02(c), _dec03(c), _dec04(c), _dec05(c), _dec06(c),
    ]
    if c.docs or any(f["kind"] == "doc.relation" for f in i.graph.facts):
        doc_review.apply(c, out)
    return Evaluation(out, c.evidence, c.coupling)


def assess(i: Inputs) -> list[dict]:
    """Rule results for callers that only need the public report."""
    return evaluate(i).rules
