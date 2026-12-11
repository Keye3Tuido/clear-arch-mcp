"""Plain data structures shared by every part of the core.

This module is the innermost layer: it imports nothing from the rest of the package.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Severity = Literal["blocking", "warning", "off"]


@dataclass(frozen=True)
class Dep:
    """A source-level reference from one project file to another."""
    src: str
    dst: str
    line: int = 0
    kind: str = "import"


@dataclass(frozen=True)
class Symbol:
    """A type declared in a file. ``abstract`` follows the counting rules in the rules doc."""
    file: str
    name: str
    abstract: bool = False
    methods: int = 0   # number of methods or member functions, when the plugin knows it
    line: int = 0


@dataclass(frozen=True)
class External:
    """A reference from a project file to something outside the project (library, header)."""
    src: str
    name: str
    line: int = 0


@dataclass(frozen=True)
class Use:
    """A named type used at one place: constructed ("new"), inherited ("extends") or used as
    an annotation or decorator ("annotation"). ``dst`` is the project file that declares it,
    or ``external`` lists the library names it comes from."""
    src: str
    line: int
    kind: str
    name: str
    dst: str | None = None
    external: tuple[str, ...] = ()


@dataclass
class Graph:
    """Dependency graph in the plugin-neutral format. All paths are project-relative POSIX paths."""
    files: set[str] = field(default_factory=set)
    deps: list[Dep] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    external: list[External] = field(default_factory=list)
    uses: list[Use] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)  # {"file", "line", "message"} from plugins
    # Structural facts for rule assessment: {"file", "line", "kind", "detail"}. Kinds:
    # signature (detail: {"name", "types"}), mutable_state, branches (detail: count),
    # sql, type_switch.
    facts: list[dict] = field(default_factory=list)

    def merge(self, other: "Graph") -> None:
        self.files |= other.files
        self.deps.extend(other.deps)
        self.symbols.extend(other.symbols)
        self.external.extend(other.external)
        self.uses.extend(other.uses)
        self.notes.extend(other.notes)
        self.facts.extend(other.facts)


@dataclass(frozen=True)
class Violation:
    """One rule violation.

    ``subject`` identifies what is wrong independent of line numbers (for example the
    dependency target), so baselines survive unrelated edits that shift lines.
    """
    rule: str
    file: str
    line: int
    subject: str
    message: str
    fix: str = ""
    severity: Severity = "blocking"
    component: str = ""  # set for component-level findings (metrics)
    files: tuple[str, ...] = ()  # every file involved (cycles), for baseline decisions

    @property
    def key(self) -> str:
        # A cycle is identified by its members; the file it is reported at can move when an
        # unrelated edge changes, and that must not turn an old cycle into a new one.
        if self.rule == "DEP-02":
            return f"{self.rule}||{self.subject}"
        return f"{self.rule}|{self.file}|{self.subject}"


@dataclass(frozen=True)
class ComponentMetrics:
    name: str
    fan_in: int
    fan_out: int
    instability: float | None
    classes: int
    abstracts: int
    abstractness: float | None
    distance: float | None
    zone: str | None = None  # "pain" | "useless" | None
