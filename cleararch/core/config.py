"""Load and validate ``arch.yml`` into typed objects."""
from __future__ import annotations

import datetime as _dt
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .yamlsubset import YamlError, loads

CONFIG_NAME = "arch.yml"

# Default severity for each rule the core implements. Users may override per rule.
DEFAULT_SEVERITY = {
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
    "TST-01": "blocking",   # production code depends on test code
    "DEP-04": "blocking",   # inner layer constructs an outer-layer type
    "DEP-10": "blocking",   # inner layer inherits from or is annotated with a forbidden framework type
}

UNCLASSIFIED = "unclassified"  # layer of components whose layer is unknown; no layer rule applies
# Rules whose result depends on which layer a component is in. While an auto-generated
# layout is unconfirmed they are reported as warnings.
LAYER_RULES = {"DEP-01", "DEP-04", "DEP-05", "DEP-08", "DEP-10", "EMB-03"}

DEFAULT_TESTS = ["tests/**", "test/**", "src/test/**", "**/__tests__/**", "**/test_*.py", "**/*_test.*",
                 "**/*.test.*", "**/*.spec.*", "**/*Test.java", "**/*Tests.java"]


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Component:
    name: str
    layer: str
    path: str
    public: tuple[str, ...] = ()


@dataclass(frozen=True)
class Exception_:
    rule: str
    path: str
    reason: str
    expires: _dt.date | None
    owner: str

    def matches(self, rule: str, file: str) -> bool:
        return self.rule == rule and (file == self.path or _under(file, self.path)
                                      or fnmatch.fnmatchcase(file, self.path))


@dataclass
class Config:
    root: Path
    layers: list[str]
    components: list[Component]
    languages: list[str] = field(default_factory=list)
    forbidden: dict[str, list[str]] = field(default_factory=dict)
    ignore: list[str] = field(default_factory=list)
    d_max: float = 0.3
    d_jump: float = 0.1
    volatility_days: int = 90
    stable_exempt: list[str] = field(default_factory=list)
    severity: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SEVERITY))
    exceptions: list[Exception_] = field(default_factory=list)
    tests: list[str] = field(default_factory=lambda: list(DEFAULT_TESTS))
    auto: bool = False        # maintained by cleararch (components follow the source tree)
    confirmed: bool = True    # false: layers are inferred, layer rules are warnings

    def ranked(self, layer: str) -> bool:
        return layer != UNCLASSIFIED

    def is_test(self, file: str) -> bool:
        return any(fnmatch.fnmatchcase(file, p) or (p.startswith("**/") and fnmatch.fnmatchcase(file, p[3:]))
                   or (p.endswith("/**") and _under(file, p[:-3])) for p in self.tests)

    def layer_rank(self, layer: str) -> int:
        return self.layers.index(layer)

    def component_of(self, file: str) -> Component | None:
        """Longest matching component path wins, so nested components are allowed."""
        best = None
        for c in self.components:
            if c.path == ".":
                continue
            if _under(file, c.path) and (best is None or len(c.path) > len(best.path)):
                best = c
        if best is None and "/" not in file:  # "." owns only files directly in the root
            best = next((c for c in self.components if c.path == "."), None)
        return best

    def by_name(self, name: str) -> Component | None:
        return next((c for c in self.components if c.name == name), None)

    def is_ignored(self, file: str) -> bool:
        return matches_ignore(file, self.ignore)

    def exception_for(self, rule: str, file: str, today: _dt.date) -> Exception_ | None:
        for e in self.exceptions:
            if e.matches(rule, file) and (e.expires is None or e.expires >= today):
                return e
        return None


def matches_ignore(file: str, patterns) -> bool:
    """Ignore-pattern matching shared by checks and arch.yml maintenance."""
    for pat in patterns:
        for p in (pat, pat[3:]) if pat.startswith("**/") else (pat,):
            if fnmatch.fnmatchcase(file, p) or _under(file, p.rstrip("/*")):
                return True
    return False


def _under(file: str, directory: str) -> bool:
    directory = directory.rstrip("/")
    return file == directory or file.startswith(directory + "/")


def _norm(path: Any, what: str) -> str:
    if not isinstance(path, str) or not path.strip():
        raise ConfigError(f"{what} must be a non-empty string")
    p = PurePosixPath(path.strip().replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts:
        raise ConfigError(f"{what} must be a relative path inside the project: {path!r}")
    return str(p).rstrip("/") if str(p) != "." else "."


def _str_list(value: Any, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ConfigError(f"{what} must be a list of strings")
    return list(value)


def _date(value: Any, what: str) -> _dt.date | None:
    if value is None:
        return None
    try:
        return _dt.date.fromisoformat(str(value))
    except ValueError as e:
        raise ConfigError(f"{what} must be a date like 2027-03-31: {value!r}") from e


def find_root(start: Path) -> Path | None:
    """Walk up from ``start`` to the nearest directory holding ``arch.yml``, but never past
    the top of the git work tree (a directory containing ``.git``), so a stray arch.yml in
    a parent folder cannot capture an unrelated repository."""
    start = start.resolve()
    for d in [start, *start.parents]:
        if (d / CONFIG_NAME).is_file():
            return d
        if (d / ".git").exists():
            return None
    return None


def load_data(root: Path) -> dict:
    path = root / CONFIG_NAME
    if not path.is_file():
        raise ConfigError(f"{CONFIG_NAME} not found in {root}")
    try:
        data = loads(path.read_text(encoding="utf-8"))
    except YamlError as e:
        raise ConfigError(f"{CONFIG_NAME}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping")
    return data


def load(root: Path) -> Config:
    return parse(load_data(root), root)


def parse(data: Any, root: Path) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping")
    known = {"version", "languages", "layers", "components", "forbidden", "ignore",
             "metrics", "rules", "exceptions", "tests", "auto", "confirmed", "retired"}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"unknown top-level keys: {', '.join(sorted(unknown))}")
    if data.get("version") != 1:
        raise ConfigError("version must be 1")

    layers = _str_list(data.get("layers"), "layers")
    if not layers:
        raise ConfigError("layers must list at least one layer, innermost first")
    if len(set(layers)) != len(layers):
        raise ConfigError("layers must be unique")

    components: list[Component] = []
    for i, raw in enumerate(data.get("components") or []):
        if not isinstance(raw, dict):
            raise ConfigError(f"components[{i}] must be a mapping")
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(f"components[{i}].name is required")
        layer = raw.get("layer")
        if layer not in layers:
            raise ConfigError(f"component {name!r}: layer {layer!r} is not in layers")
        public = raw.get("public")
        public_list = [public] if isinstance(public, str) else _str_list(public, f"{name}.public")
        comp_path = _norm(raw.get("path"), f"component {name!r} path")
        pub = tuple(_norm(p, f"component {name!r} public") for p in public_list)
        for p in pub:
            if not _under(p, comp_path):
                raise ConfigError(f"component {name!r}: public path {p!r} is outside {comp_path!r}")
        components.append(Component(name, layer, comp_path, pub))
    names = [c.name for c in components]
    if len(set(names)) != len(names):
        raise ConfigError("component names must be unique")
    paths = [c.path for c in components]
    if len(set(paths)) != len(paths):
        raise ConfigError("component paths must be unique")

    forbidden_raw = data.get("forbidden") or {}
    if not isinstance(forbidden_raw, dict):
        raise ConfigError("forbidden must map layer names to lists of patterns")
    forbidden = {}
    for layer, pats in forbidden_raw.items():
        if layer not in layers:
            raise ConfigError(f"forbidden: unknown layer {layer!r}")
        forbidden[layer] = _str_list(pats, f"forbidden.{layer}")

    tests = data.get("tests")
    m = data.get("metrics") or {}
    if not isinstance(m, dict):
        raise ConfigError("metrics must be a mapping")
    cfg = Config(root=root, layers=layers, components=components,
                 languages=_str_list(data.get("languages"), "languages"),
                 forbidden=forbidden, ignore=_str_list(data.get("ignore"), "ignore"))
    for key, typ in (("d_max", float), ("d_jump", float), ("volatility_days", int)):
        if key in m:
            if not isinstance(m[key], (int, float)) or isinstance(m[key], bool):
                raise ConfigError(f"metrics.{key} must be a number")
            setattr(cfg, key, typ(m[key]))
    cfg.stable_exempt = _str_list(m.get("stable_exempt"), "metrics.stable_exempt")
    if tests is not None:
        cfg.tests = _str_list(tests, "tests")
    for key in ("auto", "confirmed"):
        if key in data:
            if not isinstance(data[key], bool):
                raise ConfigError(f"{key} must be true or false")
            setattr(cfg, key, data[key])

    rules = data.get("rules") or {}
    if not isinstance(rules, dict):
        raise ConfigError("rules must map rule ids to blocking, warning or off")
    for rule, sev in rules.items():
        if sev not in ("blocking", "warning", "off"):
            raise ConfigError(f"rules.{rule} must be blocking, warning or off")
        cfg.severity[rule] = sev

    for i, raw in enumerate(data.get("exceptions") or []):
        if not isinstance(raw, dict):
            raise ConfigError(f"exceptions[{i}] must be a mapping")
        for req in ("rule", "path", "reason", "owner"):
            if not raw.get(req):
                raise ConfigError(f"exceptions[{i}].{req} is required")
        cfg.exceptions.append(Exception_(
            rule=str(raw["rule"]), path=_norm(raw["path"], f"exceptions[{i}].path"),
            reason=str(raw["reason"]), owner=str(raw["owner"]),
            expires=_date(raw.get("expires"), f"exceptions[{i}].expires")))
    return cfg
