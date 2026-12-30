"""Read-only inputs for analysis and immutable results shared with callers.

The graph interfaces deliberately omit the plugin merge operation and diagnostics.
A rule can also run against an immutable snapshot without constructing a mutable graph.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import AbstractSet, Literal, Protocol

Severity = Literal["blocking", "warning", "off"]


class Dependency(Protocol):
    @property
    def src(self) -> str: ...

    @property
    def dst(self) -> str: ...

    @property
    def line(self) -> int: ...

    @property
    def kind(self) -> str: ...


class Declaration(Protocol):
    @property
    def file(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def abstract(self) -> bool: ...

    @property
    def methods(self) -> int: ...

    @property
    def line(self) -> int: ...


class ExternalReference(Protocol):
    @property
    def src(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def line(self) -> int: ...


class TypeUse(Protocol):
    @property
    def src(self) -> str: ...

    @property
    def line(self) -> int: ...

    @property
    def kind(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def dst(self) -> str | None: ...

    @property
    def external(self) -> Sequence[str]: ...


class DependencyGraph(Protocol):
    @property
    def files(self) -> AbstractSet[str]: ...

    @property
    def deps(self) -> Sequence[Dependency]: ...


class RuleGraph(DependencyGraph, Protocol):
    @property
    def external(self) -> Sequence[ExternalReference]: ...

    @property
    def uses(self) -> Sequence[TypeUse]: ...


class MetricGraph(DependencyGraph, Protocol):
    @property
    def symbols(self) -> Sequence[Declaration]: ...


class AssessmentGraph(RuleGraph, MetricGraph, Protocol):
    @property
    def facts(self) -> Sequence[dict]: ...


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
