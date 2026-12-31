"""Read-only configuration needed by the rules, independent of arch.yml parsing."""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from typing import Protocol

from .model import Severity

# Default severity for each rule the core implements. Users may override per rule.
DEFAULT_SEVERITY: dict[str, Severity] = {
    "DEP-01": "blocking",   # dependency points outward
    "DEP-02": "blocking",   # dependency cycle between components
    "DEP-05": "blocking",   # forbidden library in an inner layer
    "DEP-08": "blocking",   # reaching into another component's internals
    "STR-04": "blocking",   # source file outside every registered component
    "MET-01": "warning",    # SDP: depends on a less stable component
    "MET-03": "warning",    # distance from main sequence above limit
    "MET-05": "warning",    # zone of pain
    "MET-06": "warning",    # zone of uselessness
    "EXC-01": "blocking",   # expired exception
    "DOC-LINK": "warning",  # unresolved or ambiguous document destination
    "TST-01": "blocking",   # production code depends on test code
    "DEP-04": "blocking",   # inner layer constructs an outer-layer type
    "DEP-10": "blocking",   # inner layer inherits from or is annotated with a forbidden framework type
}

UNCLASSIFIED = "unclassified"  # layer of components whose layer is unknown; no layer rule applies
# Rules whose result depends on which layer a component is in. While an auto-generated
# layout is unconfirmed they are reported as warnings.
LAYER_RULES = {"DEP-01", "DEP-04", "DEP-05", "DEP-08", "DEP-10", "EMB-03"}


class Component(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def layer(self) -> str: ...

    @property
    def path(self) -> str: ...

    @property
    def public(self) -> Sequence[str]: ...


class ExceptionView(Protocol):
    @property
    def rule(self) -> str: ...

    @property
    def path(self) -> str: ...

    @property
    def expires(self) -> dt.date | None: ...


class SourceOwnership(Protocol):
    """Classify one file without requiring the entire component inventory."""

    def component_of(self, file: str) -> Component | None: ...
    def is_test(self, file: str) -> bool: ...
    def is_ignored(self, file: str) -> bool: ...


class Layout(SourceOwnership, Protocol):
    @property
    def components(self) -> Sequence[Component]: ...


class DependencyPolicy(Layout, Protocol):
    def ranked(self, layer: str) -> bool: ...
    def layer_rank(self, layer: str) -> int: ...


class LayerPolicy(DependencyPolicy, Protocol):
    @property
    def forbidden(self) -> Mapping[str, Sequence[str]]: ...


class FindingPolicy(Protocol):
    @property
    def confirmed(self) -> bool: ...

    @property
    def severity(self) -> Mapping[str, Severity]: ...

    def exception_for(self, rule: str, file: str, today: dt.date) -> ExceptionView | None: ...


class RulePolicy(LayerPolicy, FindingPolicy, Protocol):
    @property
    def exceptions(self) -> Sequence[ExceptionView]: ...


class TrendPolicy(Protocol):
    @property
    def d_jump(self) -> float: ...


class MetricPolicy(Layout, TrendPolicy, Protocol):
    @property
    def d_max(self) -> float: ...

    @property
    def stable_exempt(self) -> Sequence[str]: ...


class AssessmentPolicy(MetricPolicy, Protocol):
    @property
    def layers(self) -> Sequence[str]: ...

    def layer_rank(self, layer: str) -> int: ...
